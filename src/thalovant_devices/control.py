# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""The satellite's local control port, called from a thread of its own.

A button must never wait for HTTP, and a satellite that is restarting must never
freeze a knob. So every call here is made by one worker thread; the daemons only
say *what* happened (`press`, `volume(+10)`, `stop`) and carry on.

The port and the token are written by the satellite to `control.json`, beside its
state file, readable by its owner only. The file is read again after a failed call,
because a satellite that restarts picks a new port and token.
"""

from __future__ import annotations

import http.client
import json
import logging
import os
import queue
import stat as statmod
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .files import read_regular

log = logging.getLogger("thalovant.devices.control")

#: How long one call may take. The satellite answers locally in milliseconds.
TIMEOUT_SECONDS = 3.0
#: A press or a step that has waited this long for the worker is not made: the person has stopped waiting,
#: and a stop that arrives a minute late starts a turn instead.
STALE_SECONDS = 5.0
#: The endpoint file is two short fields.
MAX_ENDPOINT_BYTES = 4096
#: The largest answer read: whatever listens on that port was named by the satellite's account.
MAX_ANSWER_BYTES = 2 * 1024 * 1024
#: A knob turned quickly is one step of the summed size, sent this long after the last click.
VOLUME_SETTLE_SECONDS = 0.08
#: The most a coalesced volume step may be: the satellite takes -100..100.
VOLUME_LIMIT = 100
#: Calls waiting for the worker; an old one is dropped rather than made late.
QUEUE_SIZE = 16


class ControlError(RuntimeError):
    pass


class _NoRedirect(HTTPRedirectHandler):
    """The token goes to the satellite and nowhere else, however it is asked to."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _local_opener() -> Callable[..., Any]:
    # No proxy (a `http_proxy` in a root shell must not receive the bearer token), no redirects.
    return build_opener(ProxyHandler({}), _NoRedirect).open


class ControlClient:
    """Reads the endpoint file and makes one authenticated call.

    `endpoint` is the file's path, or a function that says where it is now.
    """

    def __init__(self, endpoint: Any, *, opener: Optional[Callable[..., Any]] = None) -> None:
        self._where = endpoint if callable(endpoint) else (lambda: Path(endpoint))
        self._open = opener or _local_opener()
        #: One client serves several threads (the buttons, the weather, the alarms): the port and token are read
        #: and replaced together.
        self._lock = threading.Lock()
        self._base: Optional[str] = None
        self._token = ""
        self._loaded_from: Optional[Path] = None

    @property
    def endpoint(self) -> Path:
        return Path(self._where())

    def _load(self) -> None:
        path = self.endpoint
        try:
            info = path.stat()
            if not statmod.S_ISREG(info.st_mode) or info.st_size > MAX_ENDPOINT_BYTES:
                raise ValueError("not the satellite's endpoint file")
            data = json.loads(read_regular(path, MAX_ENDPOINT_BYTES).decode("utf-8"))
            port = int(data["port"])
            token = str(data["token"])
        except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError) as error:
            raise ControlError("no satellite is listening (%s)" % type(error).__name__) from error
        if not (0 < port < 65536) or not token:
            raise ControlError("the endpoint file is not the satellite's")
        self._base = "http://127.0.0.1:%d" % port
        self._token = token
        self._loaded_from = path

    def _forget(self) -> None:
        """Read the endpoint file again before the next request."""
        with self._lock:
            self._base = None

    def call(self, method: str, route: str, body: Optional[Dict[str, Any]] = None,
             timeout: float = TIMEOUT_SECONDS) -> Dict[str, Any]:
        """One request; raises ControlError when the satellite cannot be reached.

        A request is sent again only when it cannot have been acted on: the token was refused (a new
        satellite has a new one) or nothing was listening. A request that timed out or was cut short
        may have been done, and doing a volume step or a button press twice is not a retry.
        """
        for attempt in (0, 1):
            with self._lock:
                if self._base is None or self._loaded_from != self.endpoint:
                    self._load()
                base, token = self._base or "", self._token
            data = json.dumps(body).encode() if body is not None else None
            request = Request(base + route, data=data, method=method, headers={
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json",
            })
            try:
                with self._open(request, timeout=timeout) as response:
                    raw = response.read(MAX_ANSWER_BYTES + 1)
                if len(raw) > MAX_ANSWER_BYTES:
                    raise ValueError("the answer has no end")
                parsed = json.loads(raw or b"{}")
                return parsed if isinstance(parsed, dict) else {}
            except HTTPError as error:
                if error.code == 401 and attempt == 0:
                    self._forget()             # a new satellite, a new token
                    continue
                try:
                    parsed = json.loads(error.read(MAX_ANSWER_BYTES) or b"null")
                    if isinstance(parsed, dict):
                        return parsed
                except (ValueError, OSError, RecursionError, http.client.HTTPException):
                    pass
                return {"ok": False, "kind": "http_%d" % error.code}
            except (ConnectionRefusedError, URLError) as error:
                if isinstance(error, URLError) and not isinstance(error.reason, ConnectionRefusedError):
                    self._forget()
                    raise ControlError("the satellite did not answer (%s)" % type(error.reason).__name__) from error
                self._forget()                 # nothing was listening: it restarted on another port, or is gone
                if attempt == 0:
                    continue                   # the endpoint file is read again
                raise ControlError("the satellite is not listening") from error
            except (OSError, ValueError, RecursionError, http.client.HTTPException) as error:
                self._forget()
                raise ControlError("the satellite did not answer (%s)" % type(error).__name__) from error
        raise ControlError("the satellite did not answer")


class Actions:
    """What a button, a knob or a menu may ask of the satellite. Never blocks the caller."""

    def __init__(self, client: ControlClient, *, sleep: Callable[[float], None] = time.sleep) -> None:
        self.client = client
        self._sleep = sleep
        self._queue: "queue.Queue[Optional[Tuple[float, Callable[[], None]]]]" = queue.Queue(maxsize=QUEUE_SIZE)
        self._lock = threading.Lock()
        self._pending_volume = 0
        self._volume_queued = False
        self._thread = threading.Thread(target=self._run, name="thalovant-devices-actions", daemon=True)
        self._thread.start()
        #: Every call made, newest last: [(route, body, result or None)]. Bounded; for diagnostics and tests.
        self.history: list = []

    # -- what the devices say -------------------------------------------------

    def press(self) -> None:
        """The big button: stops a ringing alarm, else what is being said, else starts a turn."""
        self._submit(lambda: self._call("POST", "/v1/action", {}))

    def listen(self) -> None:
        self._submit(lambda: self._call("POST", "/v1/listen", {}))

    def stop(self) -> None:
        self._submit(lambda: self._call("POST", "/v1/stop", {}))

    def stop_alarm(self) -> None:
        self._submit(lambda: self._call("POST", "/v1/alarms/stop", {}))

    def volume(self, delta: int) -> None:
        """Step the volume by `delta` percent points; clicks within a moment are one step."""
        delta = int(delta)
        if delta == 0:
            return
        with self._lock:
            self._pending_volume = max(-VOLUME_LIMIT, min(VOLUME_LIMIT, self._pending_volume + delta))
            if self._volume_queued:
                return
            self._volume_queued = True
        self._submit(self._send_volume, volume=True)

    def ask_quietly(self, text: str) -> bool:
        """Put a question to the hub with nothing spoken. Blocks while the hub answers: call it from a thread."""
        try:
            answer = self.client.call("POST", "/v1/ask", {"text": text, "speak": False}, timeout=15.0)
        except ControlError as error:
            log.warning("control: %s", error)
            return False
        return bool(answer.get("ok"))

    def alarms(self) -> Optional[list]:
        """Every alarm, timer and reminder the satellite holds, or None when it cannot say. Blocks: call it from a
        thread."""
        try:
            answer = self.client.call("GET", "/v1/alarms")
        except ControlError as error:
            log.debug("control: %s", error)
            return None
        items = answer.get("items")
        return items if isinstance(items, list) else None

    def mic(self, muted: bool, heard: Optional[Callable[[], None]] = None) -> None:
        """What the board's own microphone is. `heard` is called once the satellite has answered, whatever it
        answered; never for a call not made or lost. It lifts no mute from the dashboard (`lift`: false): a report,
        which may be sent again or at a start, is not a hand. (A satellite before 0.13.4 does not read `lift`.)"""
        def job() -> None:
            body = {"muted": bool(muted), "lift": False}
            if self._call("POST", "/v1/mic", body) is not None and heard is not None:
                heard()

        self._submit(job)

    def lift_mic(self, done: Callable[[bool], None], ident: str = "",
                 still: Optional[Callable[[], bool]] = None) -> None:
        """A hand at the device turns on a microphone muted from the dashboard: the mute `ident` names, and no other.
        `still` is asked just before the call is made (it may have waited its turn), and no says it is not made.
        `done` is told whether the satellite did; a call dropped because it waited too long is not made late, and says
        nothing."""
        def job() -> None:
            if still is not None and not still():
                done(False)
                return
            body: Dict[str, Any] = {"muted": False, "lift": True}
            if ident:
                body["id"] = ident
            result = self._call("POST", "/v1/mic", body)
            done(result is not None and result.get("ok") is True)

        self._submit(job)

    # -- the worker -----------------------------------------------------------

    def _submit(self, job: Callable[[], None], *, volume: bool = False) -> None:
        try:
            self._queue.put_nowait((time.monotonic(), job))
        except queue.Full:
            if volume:
                with self._lock:
                    self._volume_queued = False
            log.warning("control: too many calls waiting; this one was not made")

    def _send_volume(self) -> None:
        self._sleep(VOLUME_SETTLE_SECONDS)
        with self._lock:
            delta, self._pending_volume = self._pending_volume, 0
            self._volume_queued = False
        if delta:
            self._call("POST", "/v1/volume/step", {"delta": delta})

    def _call(self, method: str, route: str, body: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        result: Optional[Dict[str, Any]] = None
        try:
            result = self.client.call(method, route, body)
            if result.get("ok") is False:
                log.warning("control: %s %s was refused (%s)", method, route, result.get("kind"))
        except ControlError as error:
            log.warning("control: %s %s: %s", method, route, error)
        except Exception:  # noqa: BLE001 - a bug in one call must not kill the worker
            log.exception("control: %s %s failed", method, route)
        self.history.append((route, body, result))
        del self.history[:-64]
        return result

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            queued_at, job = item
            if time.monotonic() - queued_at > STALE_SECONDS:
                log.warning("control: a call waited %.0f s for a satellite that did not answer: not made late", time.monotonic() - queued_at)
                with self._lock:
                    if job == self._send_volume:
                        self._volume_queued = False
                        self._pending_volume = 0
                continue
            try:
                job()
            except Exception:  # noqa: BLE001
                log.exception("control: a job failed")

    def close(self, timeout: float = 2.0) -> None:
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        self._thread.join(timeout)

    def drain(self, timeout: float = 2.0) -> bool:
        """Wait until the worker has done what was asked (tests, shutdown)."""
        done = threading.Event()
        try:
            self._queue.put((time.monotonic() + STALE_SECONDS, done.set), timeout=timeout)
        except queue.Full:
            return False
        return done.wait(timeout)

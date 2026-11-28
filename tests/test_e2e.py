# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""The whole path, with a real serial stack: pyserial -> TCP -> the ported firmware, and the control port over HTTP."""

import asyncio
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

from tests.fakes import wait_for
from tests.harness import HAVE_FIRMWARE, doc, needs_firmware
from tests.test_state_config_control import FakeSatellite
from thalovant_devices import config
from thalovant_devices.mark1 import glyphs
from thalovant_devices.mark1.daemon import Mark1Service, ask
from thalovant_devices.mark1.link import open_serial
from thalovant_devices.runtime import Stopper, run_loop

if HAVE_FIRMWARE:
    from ovos_virtual_mark1.arduino import VirtualArduino
    from ovos_virtual_mark1.serial_server import SerialServer


class VirtualFaceplate:
    """The virtual Arduino and its serial-over-TCP server, on a thread of their own, in real time."""

    def __init__(self):
        self.arduino = VirtualArduino()
        self.server = SerialServer(self.arduino, "127.0.0.1", 0)
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        self.halt = False
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        assert self.ready.wait(5)

    def _run(self):
        asyncio.set_event_loop(self.loop)

        async def main():
            await self.server.start()
            self.ready.set()
            while not self.halt:
                self.arduino.tick()
                await self.server.flush()
                await asyncio.sleep(0.02)
            await self.server.stop()

        self.loop.run_until_complete(main())
        self.loop.close()

    @property
    def url(self):
        return "socket://127.0.0.1:%d" % self.server.port

    def press(self):
        self.loop.call_soon_threadsafe(self.arduino.press_button)

    def turn(self, clockwise):
        self.loop.call_soon_threadsafe(self.arduino.turn_knob, clockwise)

    def stop(self):
        self.halt = True
        self.thread.join(3)


@needs_firmware
class EndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.state_path = self.dir / "voice-state.json"
        self.control_path = self.dir / "control.json"
        self.sat = FakeSatellite()
        self.sat.endpoint(self.control_path)
        self.face = VirtualFaceplate()
        # The daemon here reads the real clock, and at night an idle clock is dark: no night in this test.
        cfg, problems = config.validate({"mark1": {"port": self.face.url, "mouth": {"idle": "clock"}, "night": {"enabled": False}}})
        self.assertEqual(problems, [])
        self.service = Mark1Service(cfg.mark1, self.state_path, self.control_path,
                                    opener=lambda: open_serial(self.face.url, 9600),
                                    socket_path=str(self.dir / "mark1.sock"),
                                    level_path=self.dir / "level.json")
        self.write_state(doc("listening"))
        self.stopper = Stopper()
        self.service.link.start()
        self.service._serve()
        self.loop_thread = threading.Thread(
            target=run_loop, args=(self.service.reader, self.service.tick), kwargs={"interval": 0.05, "stopper": self.stopper}, daemon=True)
        self.loop_thread.start()

    def tearDown(self):
        self.stopper.event.set()
        self.loop_thread.join(3)
        self.service.link.stop()
        self.service.actions.close()
        self.service._unserve()
        self.face.stop()
        self.sat.close()
        self.tmp.cleanup()

    def write_state(self, document):
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(document))
        os.replace(tmp, self.state_path)
        os.utime(self.state_path, None)

    def mouth_text(self):
        return self.face.arduino.mouth.matrix.rows()

    def test_the_scene_is_drawn_and_follows_the_turn(self):
        a = self.face.arduino
        self.assertTrue(wait_for(lambda: a.eyes.color == (125 << 16 | 143 << 8 | 255), timeout=8))
        self.assertTrue(wait_for(lambda: a.mouth.state.value == "icon", timeout=8))      # the idle clock
        self.write_state(doc("hearing"))
        self.assertTrue(wait_for(lambda: a.mouth.state.value == "listen", timeout=5))
        self.assertEqual(a.eyes.color, 26 << 16 | 199 << 8 | 255)
        self.write_state(doc("thinking"))
        self.assertTrue(wait_for(lambda: a.mouth.state.value == "think", timeout=5))
        self.write_state(doc("speaking"))
        self.assertTrue(wait_for(lambda: a.mouth.state.value in ("talk", "viseme"), timeout=5))
        self.write_state(doc("listening"))
        self.assertTrue(wait_for(lambda: a.mouth.state.value == "icon", timeout=5))

    def test_the_knob_and_the_button_reach_the_satellite(self):
        a = self.face.arduino
        self.assertTrue(wait_for(lambda: a.eyes.color == (125 << 16 | 143 << 8 | 255), timeout=8))
        self.face.press()
        self.assertTrue(wait_for(lambda: any(r[1] == "/v1/action" for r in self.sat.requests), timeout=5))
        self.face.turn(True)
        self.assertTrue(wait_for(lambda: any(r[1] == "/v1/volume/step" and r[2] == {"delta": 10} for r in self.sat.requests), timeout=5))
        self.face.turn(False)
        self.assertTrue(wait_for(lambda: any(r[1] == "/v1/volume/step" and r[2] == {"delta": -10} for r in self.sat.requests), timeout=5))
        self.assertTrue(all(r[3] == "Bearer s3cret" for r in self.sat.requests))

    def test_a_message_scrolls_and_the_tool_socket_works(self):
        a = self.face.arduino
        self.assertTrue(wait_for(lambda: a.mouth.state.value == "icon", timeout=8))
        self.assertTrue(ask({"cmd": "text", "text": "Hello from a tool"}, str(self.dir / "mark1.sock"))["ok"])
        self.assertTrue(wait_for(lambda: a.mouth.state.value == "text", timeout=5))
        self.assertEqual(a.mouth.text, "HELLO FROM A TOOL")
        status = ask({"cmd": "status"}, str(self.dir / "mark1.sock"))
        self.assertTrue(status["ok"] and status["connected"])
        self.assertEqual(status["firmware"], "1.4.2")
        self.assertFalse(ask({"cmd": "raw", "line": "a\nb"}, str(self.dir / "mark1.sock"))["ok"])
        self.assertFalse(ask({"cmd": "nope"}, str(self.dir / "mark1.sock"))["ok"])

    def test_the_faceplate_restarting_under_us_is_drawn_again(self):
        a = self.face.arduino
        self.assertTrue(wait_for(lambda: a.eyes.color == (125 << 16 | 143 << 8 | 255), timeout=8))
        self.write_state(doc("thinking"))
        self.assertTrue(wait_for(lambda: a.mouth.state.value == "think", timeout=5))
        # a brown-out: the Arduino restarts and prints its banner
        self.face.loop.call_soon_threadsafe(lambda: (self.face.arduino.handle_line("system.reset")))
        self.assertTrue(wait_for(lambda: a.eyes.color == (133 << 16 | 71 << 8 | 242) and a.mouth.state.value == "think", timeout=8))


if __name__ == "__main__":
    unittest.main()

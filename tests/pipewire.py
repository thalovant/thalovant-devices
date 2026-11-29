# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""A PipeWire to test the mute against.

The graph is what `pw-dump` printed on PipeWire 1.4.2 with WirePlumber 0.5.8 over virtual sound cards
(`data/mute/*.json`), and the tools do what they were seen to do there:

* `wpctl set-mute` on a node of a sound card changes the card's route, and the card tells the node (both of its flags)
  only when that is a change. On any other node it writes the node's `mute` alone.
* A node applies `softMute` once it has been told any soft value, and `mute` while it was last told `mute` alone.
* `pw-cli set-param` writes the node. It succeeds whether or not anything changed.
* A node nothing has recorded from keeps publishing the flags it was made with. Recorded from, it runs, is linked to
  its recorder and publishes what it holds; left alone it goes back to idle.
"""

import json
import subprocess
from pathlib import Path

DATA = Path(__file__).parent / "data" / "mute"
RAW = "alsa_input.platform-snd_aloop.0.analog-stereo"
DUMMY = "alsa_input.platform-snd_dummy.0.stereo-fallback"


def recorded(name):
    return json.loads((DATA / (name + ".json")).read_text())


class PipeWire:
    def __init__(self, shape="open"):
        self.load(shape)
        self.calls = []
        #: PipeWire is not running / `pw-cli` succeeds and changes nothing / `wpctl` fails.
        self.down = self.deaf = self.wpctl_fails = False
        #: Called after every tool run, to look at what is claimed meanwhile.
        self.watch = None

    def load(self, shape):
        """A start: new nodes, as recorded."""
        self.graph = recorded(shape)
        #: What each node holds, published or not: [mute, soft mute, soft flags apply].
        self.inside = {}
        self.never_run = set()
        for item in self.graph:
            own = self._own(item)
            if own is not None:
                self.inside[item["id"]] = [own["mute"], own["softMute"], True]

    # -- looking ------------------------------------------------------------------------------

    @staticmethod
    def _own(item):
        listed = (item["info"].get("params") or {}).get("Props") or []
        return listed[0] if listed else None

    def node(self, name):
        return next(i for i in self.graph if i["info"].get("props", {}).get("node.name") == name)

    def by_id(self, ident):
        return next((i for i in self.graph if i["id"] == int(ident)), None)

    def route(self, item):
        props = item["info"]["props"]
        if "device.id" not in props:
            return None
        card = self.by_id(props["device.id"])
        return next(r for r in card["info"]["params"]["Route"]
                    if r["direction"] == "Input" and r["device"] == props["card.profile.device"])["props"]

    def microphones(self):
        return [i for i in self.graph if i["info"].get("props", {}).get("node.name") in (RAW, DUMMY)]

    def hears(self, name):
        """Whether sound gets through the node."""
        mute, soft, soft_applies = self.inside[self.node(name)["id"]]
        return not (soft if soft_applies else mute)

    def all_silent(self):
        return not any(self.hears(i["info"]["props"]["node.name"]) for i in self.microphones())

    def nothing_heard(self):
        """Whether no sound gets through a node that anything could be hearing."""
        heard = [i["info"]["props"]["node.name"] for i in self.microphones()]
        return not any(self.hears(n) for n in heard
                       if self.linked(n) or self.node(n)["info"].get("state") != "suspended")

    # -- what happens -------------------------------------------------------------------------

    def _publish(self, ident):
        item = self.by_id(ident)
        if ident not in self.never_run:
            own = self._own(item)
            own["mute"], own["softMute"] = self.inside[ident][:2]

    def tell_node(self, name, mute=None, soft=None):
        ident = self.node(name)["id"]
        held = self.inside[ident]
        if mute is not None:
            held[0] = mute
            held[2] = False
        if soft is not None:
            held[1] = soft
            held[2] = True
        self._publish(ident)

    def never_ran(self, name):
        item = self.node(name)
        self.never_run.add(item["id"])
        item["info"]["state"] = "suspended"

    def linked(self, name):
        ident = self.node(name)["id"]
        return any(i["info"].get("output-node-id") == ident for i in self.graph if i["type"].endswith(":Link"))

    def run_node(self, name):
        """Something records from it: it runs, and publishes what it holds."""
        item = self.node(name)
        ident = item["id"]
        self.never_run.discard(ident)
        item["info"]["state"] = "running"
        if not self.linked(name):
            self.graph.append({"id": 900 + ident, "type": "PipeWire:Interface:Link",
                               "info": {"output-node-id": ident, "input-node-id": 999, "props": {}}})
        self._publish(ident)

    def unlink(self, name):
        ident = self.node(name)["id"]
        self.graph = [i for i in self.graph
                      if not (i["type"].endswith(":Link") and i["info"].get("output-node-id") == ident)]
        item = self.node(name)
        if item["info"].get("state") == "running":
            item["info"]["state"] = "idle"             # nothing takes its sound any more

    # -- the tools ----------------------------------------------------------------------------

    def __call__(self, command, **kwargs):
        self.calls.append((list(command), kwargs.get("env", {}).get("XDG_RUNTIME_DIR"), kwargs.get("timeout")))
        code, out = self._run(command)
        if self.watch is not None:
            self.watch(command)
        return subprocess.CompletedProcess(command, code, out, "")

    def _run(self, command):
        if self.down:
            return 1, ""
        if command[0] == "pw-dump":
            return 0, json.dumps(self.graph)
        item = self.by_id(command[2] if command[0] == "wpctl" else command[2])
        if item is None:
            return 1, ""
        name = item["info"]["props"]["node.name"]
        if command[:2] == ["wpctl", "set-mute"]:
            if self.wpctl_fails:
                return 1, ""
            value, route = command[3] == "1", self.route(item)
            if route is None:
                self.tell_node(name, mute=value)
            elif route["mute"] != value:
                route["mute"] = value
                self.tell_node(name, mute=value, soft=value)
            return 0, ""
        if command[:2] == ["pw-cli", "set-param"] and command[3] == "Props":
            if not self.deaf:
                wanted = json.loads(command[4])
                own = self._own(item)
                for key in ("channelVolumes", "channelMap", "softVolumes"):
                    if key in wanted:
                        own[key] = wanted[key]
                self.tell_node(name, mute=wanted.get("mute"), soft=wanted.get("softMute"))
            return 0, ""
        raise AssertionError("unexpected command %r" % command)

    # -- what was written ---------------------------------------------------------------------

    def writes(self):
        return [c for c, _, _ in self.calls if c[0] != "pw-dump"]

    def told(self):
        """(node id, its new Props) for every `pw-cli set-param`."""
        return [(int(c[2]), json.loads(c[4])) for c in self.writes() if c[0] == "pw-cli"]

    def opening_writes(self):
        """Every write that could let sound through."""
        return [c for c in self.writes()
                if (c[0] == "wpctl" and c[3] != "1")
                or (c[0] == "pw-cli" and not (json.loads(c[4]).get("mute") and json.loads(c[4]).get("softMute")))]

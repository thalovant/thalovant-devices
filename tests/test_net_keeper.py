# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""net-keeper's decisions, with every command faked (tools/net-keeper)."""

import importlib.machinery
import importlib.util
import time
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent / "tools" / "net-keeper" / "net-keeper"
SLOW = "0% packet loss\nrtt = 4.0/41.0/200.0/50.0 ms"


def load_keeper():
    loader = importlib.machinery.SourceFileLoader("net_keeper", str(SOURCE))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("net_keeper", loader))
    loader.exec_module(module)
    return module


class KeeperTests(unittest.TestCase):
    def world(self, current="main", preferred="", visible=None, freq=5765, ping="0% packet loss\nrtt = 1.0/7.0/9.0/1.0 ms",
              up_ok=True, busy="", state=None):
        keeper = load_keeper()
        calls, now_on = [], [current]

        def run(*command, timeout=90):
            calls.append(command)
            if command[:4] == ("nmcli", "-t", "-f", "NAME,DEVICE"):
                return 0, "%s:wlan0\nlo:lo\n" % now_on[0]
            if command[:3] == ("nmcli", "-g", "802-11-wireless.ssid"):
                return 0, "SSID-" + command[-1]
            if "IN-USE,FREQ" in command:
                return 0, "*:%d MHz\n :2437 MHz\n" % freq
            if "SIGNAL,SSID" in command:
                return 0, "" if visible is None else "%d:SSID-%s\n" % (visible, preferred)
            if command[0] == "ip":
                return 0, "default via 10.0.0.1 proto dhcp"
            if command[0] == "ping":
                return 0, ping if now_on[0] != "broken" else "100% packet loss"
            if "up" in command:
                name = command[command.index("up") + 1]
                ok = up_ok if name != current else True
                if ok:
                    now_on[0] = name
                return (0 if ok else 1), ""
            raise AssertionError(command)

        store = dict(state or {})
        keeper.run = run
        keeper.busy = lambda: busy
        keeper.settings = lambda: {"preferred": preferred} if preferred else {}
        keeper.load = lambda: dict(store)
        keeper.save = lambda s: (store.clear(), store.update(s))
        keeper.say = lambda text: None
        keeper.time.sleep = lambda seconds: None
        self.addCleanup(setattr, keeper.time, "sleep", time.sleep)
        return keeper, (lambda: [c[c.index("up") + 1] for c in calls if "up" in c]), now_on, store

    def test_moves_to_the_preferred_network_when_it_is_seen(self):
        keeper, ups, on, _ = self.world(preferred="low", visible=70)
        keeper.main([])
        self.assertEqual((ups(), on), (["low"], ["low"]))

    def test_stays_when_the_preferred_network_is_unseen_or_weak(self):
        for visible in (None, 20):
            keeper, ups, _, _ = self.world(preferred="low", visible=visible)
            keeper.main([])
            self.assertEqual(ups(), [], visible)

    def test_goes_back_when_it_cannot_connect_or_the_router_does_not_answer_there(self):
        for kw in (dict(preferred="low", up_ok=False), dict(preferred="broken")):
            keeper, ups, on, _ = self.world(visible=70, **kw)
            keeper.main([])
            self.assertEqual((ups(), on), ([kw["preferred"], "main"], ["main"]))

    def test_changes_at_most_once_an_hour_and_leaves_a_busy_board_alone(self):
        for kw in (dict(state={"changed": time.time() - 60}), dict(busy="music is playing")):
            keeper, ups, _, _ = self.world(preferred="low", visible=70, **kw)
            keeper.main([])
            self.assertEqual(ups(), [], kw)

    def test_reconnects_5_ghz_after_two_slow_runs_not_one(self):
        keeper, ups, _, store = self.world(ping=SLOW)
        keeper.main([])
        self.assertEqual(ups(), [])
        keeper, ups, _, _ = self.world(ping=SLOW, state=store)
        keeper.main([])
        self.assertEqual(ups(), ["main"])

    def test_never_reconnects_2_4_ghz_and_a_good_run_forgets_the_slow_one(self):
        keeper, ups, _, _ = self.world(ping=SLOW, freq=2437, state={"slow": 5})
        keeper.main([])
        self.assertEqual(ups(), [])
        keeper, ups, _, store = self.world(state={"slow": 1})
        keeper.main([])
        self.assertEqual((store.get("slow"), ups()), (0, []))

    def test_loss_counts_as_slow(self):
        keeper, ups, _, _ = self.world(ping="20% packet loss\nrtt = 4.0/7.0/9.0/1.0 ms", state={"slow": 1})
        keeper.main([])
        self.assertEqual(ups(), ["main"])

    def test_a_dry_run_and_no_connection_change_nothing(self):
        keeper, ups, _, store = self.world(ping=SLOW, state={"slow": 1}, preferred="low", visible=70)
        keeper.main(["--dry-run"])
        self.assertEqual((ups(), store), ([], {"slow": 1}))
        keeper, ups, _, _ = self.world(current="")
        keeper.main([])
        self.assertEqual(ups(), [])


if __name__ == "__main__":
    unittest.main()

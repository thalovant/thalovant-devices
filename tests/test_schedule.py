# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""The Mark 1's view of the alarms and timers, and what it shows of them."""

from __future__ import annotations

import unittest
from datetime import datetime

from tests.harness import Bench, needs_firmware
from thalovant_devices import state
from thalovant_devices.mark1 import director as d
from thalovant_devices.mark1 import glyphs
from thalovant_devices.mark1.schedule import News, Schedule, parse
from tests.harness import doc

WALL = 1_000_000.0


def item(kind="alarm", ident="a", due=WALL + 3600.0, state_name="scheduled", **extra):
    return {"kind": kind, "id": ident, "label": "", "due": due, "repeat": None, "state": state_name, **extra}


def snap(state_name="listening", alive=True, alarms=None):
    extra = {} if alarms is None else {"alarms": alarms}
    return state.parse(doc(state_name, **extra), alive=alive)


class ScheduleTests(unittest.TestCase):
    def schedule(self):
        self.answers: list = []
        self.asked = 0

        def fetch():
            self.asked += 1
            return self.answers[-1] if self.answers else None

        self.now = 0.0
        return Schedule(fetch, run=lambda job: job())

    def look(self, schedule, items, *, wall=WALL, after=30.0):
        self.answers.append(items)
        self.now += after
        return schedule.tick(snap(), self.now, wall)

    def test_reminders_and_rubbish_are_not_items(self):
        for raw in (item("reminder"), {"kind": "alarm"}, item(due="soon"), item(state_name="cancelled"), None, "x"):
            self.assertIsNone(parse(raw), raw)
        self.assertEqual(parse(item("timer", duration=300)).duration, 300.0)

    def test_what_was_there_at_first_is_not_news_and_what_changes_is(self):
        s = self.schedule()
        self.assertIsNone(self.look(s, [item()]))
        new = self.look(s, [item(), item("timer", "t", WALL + 60.0)])
        self.assertEqual((new.what, new.item.kind), ("set", "timer"))
        self.assertIsNone(self.look(s, [item(), item("timer", "t", WALL + 60.4)]))      # rounding
        moved = self.look(s, [item(due=WALL + 7200.0), item("timer", "t", WALL + 60.0)])
        self.assertEqual((moved.what, moved.item.id), ("set", "a"))
        gone = self.look(s, [item(due=WALL + 7200.0)])
        self.assertEqual((gone.what, gone.item.kind), ("cancelled", "timer"))
        snoozed = self.look(s, [item(due=WALL + 540.0, state_name="snoozed")])
        self.assertEqual(snoozed.what, "snoozed")

    def test_a_ring_that_ends_and_a_repeat_that_moves_on_are_not_news(self):
        s = self.schedule()
        self.look(s, [item(due=WALL + 2.0), item("timer", "t", WALL - 1.0, "ringing")])
        self.assertIsNone(self.look(s, [item(due=WALL + 86400.0)]))                # rang, stopped, and moved on
        self.assertIsNone(self.look(s, [item(due=WALL + 86400.0, state_name="ringing")], wall=WALL + 86400.0))
        self.assertIsNone(self.look(s, [item(due=WALL + 2 * 86400.0)], wall=WALL + 86460.0))

    def test_the_hubs_own_copy_of_a_snooze_is_not_news(self):
        # A repeating alarm snoozed on the satellite: the hub names its own copy of the snooze later.
        s = self.schedule()
        weekday = item(ident="weekday", due=WALL + 86400.0)
        self.look(s, [weekday])
        new = self.look(s, [weekday, item(ident="local-1", due=WALL + 540.0, state_name="snoozed")])
        self.assertEqual(new.what, "snoozed")
        self.assertIsNone(self.look(s, [weekday, item(ident="hub-77", due=WALL + 540.4, state_name="snoozed")]))
        self.assertIsNone(self.look(s, [weekday, item(ident="hub-78", due=WALL + 560.0)]))
        # A one-off snoozed, then listed by the hub with a due a little off.
        s = self.schedule()
        self.look(s, [item(due=WALL + 540.0, state_name="snoozed")])
        self.assertIsNone(self.look(s, [item(due=WALL + 570.0)]))
        # Cancelling a snooze, or setting something else, still is news.
        s = self.schedule()
        self.look(s, [item(due=WALL + 540.0, state_name="snoozed")])
        self.assertEqual(self.look(s, []).what, "cancelled")
        s = self.schedule()
        self.look(s, [item(due=WALL + 540.0, state_name="snoozed")])
        other = self.look(s, [item(ident="b", due=WALL + 7200.0)])
        self.assertEqual((other.what, other.item.id), ("set", "b"))

    def test_a_satellite_catching_up_is_not_news(self):
        s = self.schedule()
        self.look(s, [])
        self.assertIsNone(self.look(s, [item(ident=str(n)) for n in range(5)]))
        self.assertIsNone(self.look(s, []))

    def test_a_restarted_satellite_starts_over(self):
        s = self.schedule()
        self.look(s, [item()])
        s.tick(snap("down", alive=False), self.now + 1, WALL)
        self.assertEqual(s.waiting(snap("down", alive=False), WALL), [])
        self.assertIsNone(self.look(s, [item(), item(ident="b")]))

    def test_it_asks_when_the_file_changes_after_a_conversation_and_now_and_then(self):
        s = self.schedule()
        self.answers.append([])
        s.tick(snap(), 0.0, WALL)
        for step in range(1, 100):
            s.tick(snap(), step * 0.1, WALL)
        self.assertEqual(self.asked, 1)
        s.tick(snap("hearing"), 10.0, WALL)
        s.tick(snap("thinking"), 10.5, WALL)
        self.assertEqual(self.asked, 1)
        s.tick(snap("speaking"), 11.0, WALL)
        self.assertEqual(self.asked, 2)
        s.tick(snap("listening"), 12.0, WALL)
        self.assertEqual(self.asked, 3)
        named = {"ringing": None, "paused": False, "next": item()}
        s.tick(snap(alarms=named), 13.0, WALL)
        self.assertEqual(self.asked, 4)
        s.tick(snap(alarms=named), 40.0, WALL)
        self.assertEqual(self.asked, 5)

    def test_a_satellite_that_cannot_say_leaves_the_files_next_item(self):
        s = self.schedule()
        named = {"ringing": None, "paused": False, "next": item("timer", "t", WALL + 90.0)}
        s.tick(snap(alarms=named), 1.0, WALL)
        self.assertEqual([i.id for i in s.waiting(snap(alarms=named), WALL)], ["t"])
        self.assertEqual(s.waiting(snap(alarms=named), WALL + 91.0), [])

    def test_a_second_question_waits_for_the_first(self):
        jobs: list = []
        s = Schedule(lambda: [], run=jobs.append)
        s.tick(snap(), 0.0, WALL)
        s.tick(snap(), 100.0, WALL)
        self.assertEqual(len(jobs), 1)
        jobs[0]()                                   # asks twice: once more for what came meanwhile
        s.tick(snap(), 200.0, WALL)
        self.assertEqual(len(jobs), 2)

    def test_a_fetch_that_raises_is_not_fatal(self):
        def broken():
            raise RuntimeError("boom")

        s = Schedule(broken, run=lambda job: job())
        self.assertIsNone(s.tick(snap(), 0.0, WALL))
        self.assertIsNone(s.tick(snap(), 100.0, WALL))


@needs_firmware
class FaceTests(unittest.TestCase):
    def bench(self, **mark1):
        b = Bench(mark1={"eyes": {"idle_blink": False}, **mark1})
        self.items: list = []
        b.director.schedule.fetch = lambda: list(self.items)
        b.director.schedule._run = lambda job: job()
        b.advance(2.5, b.snap("listening"))
        return b

    def due(self, b, seconds):
        return b.local.timestamp() + seconds

    def seen(self, b, seconds, snapshot=None):
        faces = []
        for _ in range(int(seconds / 0.25)):
            b.advance(0.25, snapshot or b.snap("listening"))
            if b.director._mouth is not None and (not faces or faces[-1] != b.director._mouth):      # None: redrawn
                faces.append(b.director._mouth)
        return faces

    def converse(self, b, reply=None):
        b.advance(0.5, b.snap("hearing"))
        b.advance(0.5, b.snap("thinking"))
        b.advance(0.5, b.snap("speaking"))

    def test_a_long_timer_takes_turns_with_the_clock_and_a_short_one_keeps_the_mouth(self):
        b = self.bench(mouth={"idle": "clock"})
        self.items = [item("timer", "t", self.due(b, 3 * 3600), duration=3 * 3600)]
        b.advance(25.0, b.snap("listening"))
        kinds = {face[0] for face in self.seen(b, 90.0)}
        self.assertEqual(kinds, {"clock", "timer"})
        self.items = [item("timer", "t", self.due(b, 300), duration=600)]
        b.advance(25.0, b.snap("listening"))
        self.assertEqual({face[0] for face in self.seen(b, 90.0)}, {"timer"})
        self.assertEqual(b.director._mouth, ("timer", 300, 16, 0))                # half the bar is left

    def test_two_timers_show_the_sooner_with_a_dot_for_the_other(self):
        b = self.bench()
        self.items = [item("timer", "late", self.due(b, 500)), item("timer", "soon", self.due(b, 120))]
        b.advance(25.0, b.snap("listening"))
        self.assertEqual(b.director._mouth, ("timer", 120, None, 1))
        self.assertEqual(b.mouth_bitmap().text(), glyphs.countdown_face(120, more=1).text())

    def test_a_short_timer_shows_without_the_hub_and_while_muted(self):
        b = self.bench()
        self.items = [item("timer", "t", self.due(b, 120))]
        b.advance(25.0, b.snap("listening"))
        offline = {"connected": False, "host": "h", "name": None, "changed": None, "error": "x"}
        b.advance(1.0, b.snap("listening", hub=offline))
        self.assertEqual(b.director._mouth[0], "timer")
        b.director.mic_muted = True
        b.advance(1.0, b.snap("listening"))
        self.assertEqual(b.director._mouth[0], "timer")

    def weather_card(self, b):
        return {"current": {"kind": "weather", "id": "w", "shown_at": 9.0, "figures": {"temperature": "3"}, "icon": "rain"}}

    def test_a_timer_about_to_end_comes_back_after_a_weather_card(self):
        b = self.bench()
        self.items = [item("timer", "t", self.due(b, 300))]
        b.advance(25.0, b.snap("listening"))
        card = self.weather_card(b)
        b.advance(1.0, b.snap("listening", display=card))
        self.assertEqual(b.director._mouth[0], "weather")
        b.advance(d.CARD_OVER_TIMER_SECONDS, b.snap("listening", display=card))
        self.assertEqual(b.director._mouth[0], "timer")

    def test_nothing_interrupts_a_timers_last_minute(self):
        b = self.bench()
        self.items = [item("timer", "t", self.due(b, 45))]
        b.advance(25.0, b.snap("listening"))
        note = {"count": 1, "unread": 1, "items": [{"id": "n", "title": "Mail", "body": "A long one to read", "read": False}]}
        kinds = {face[0] for face in self.seen(b, 5.0, b.snap("listening", display=self.weather_card(b), notifications=note))}
        self.assertEqual(kinds, {"timer"})
        b.director.mic_muted = True
        self.assertEqual({face[0] for face in self.seen(b, 3.0, b.snap("listening", notifications=note))}, {"timer"})
        self.items = []
        b.director.mic_muted = False
        b.local = datetime.fromtimestamp(b.local.timestamp() + 60)
        faces = self.seen(b, 12.0, b.snap("listening", notifications=note))
        self.assertIn("text", [face[0] for face in faces])                    # read once the timer is over

    def test_the_eyes_warn_of_a_timers_end_even_with_its_countdown_off(self):
        b = self.bench(mouth={"timers": False})
        self.items = [item("timer", "t", self.due(b, 8))]
        b.advance(25.0, b.snap("listening"))
        self.assertEqual(b.director._eyes.color, d.AMBER)
        self.assertNotEqual(b.director._mouth[0], "timer")

    def test_a_long_timer_is_glimpsed_at_night_and_shares_with_the_offline_mark(self):
        b = self.bench(mouth={"idle": "info"})
        b.local = datetime(2026, 11, 22, 23, 30)
        self.items = [item("timer", "t", self.due(b, 3600))]
        b.advance(25.0, b.snap("listening"))
        faces = [face[0] for face in self.seen(b, 70.0)]
        self.assertEqual(set(faces), {"blank", "timer"})
        day = self.bench()
        self.items = [item("timer", "t", self.due(day, 3600))]
        day.advance(25.0, day.snap("listening"))
        offline = {"connected": False, "host": "h", "name": None, "changed": None, "error": "x"}
        self.assertEqual({face[0] for face in self.seen(day, 90.0, day.snap("listening", hub=offline))}, {"icon", "timer"})

    def test_the_clock_between_the_bells_follows_the_satellites_style(self):
        b = self.bench()
        ringing = {"ringing": item(ident="a", state_name="ringing"), "next": None, "paused": False}
        faces = self.seen(b, 9.0, b.snap("listening", alarms=ringing, clock="half"))
        self.assertIn(("clock", 14, 30, True), faces)

    def test_what_a_ring_says_of_itself_is_not_scrolled_afterwards(self):
        b = self.bench()
        ringing = {"ringing": item("timer", "t", state_name="ringing"), "next": None, "paused": False}
        reply = {"text": "Your timer is done.", "at": 90.0, "lang": "en-US"}
        b.advance(2.0, b.snap("listening", alarms=ringing))
        b.advance(2.0, b.snap("listening", alarms=ringing, last_reply=reply))
        faces = self.seen(b, 8.0, b.snap("listening", last_reply=reply))
        self.assertNotIn("text", [face[0] for face in faces])

    def test_a_coming_alarm_takes_turns_and_marks_the_clock(self):
        b = self.bench(mouth={"idle": "clock"})
        self.items = [item(due=self.due(b, 5 * 3600))]
        b.advance(25.0, b.snap("listening"))
        faces = self.seen(b, 60.0)
        self.assertIn(("clock", 14, 30, False, True), faces)
        alarm = next(face for face in faces if face[0] == "alarm")
        self.assertEqual(alarm, ("alarm", 19, 30, False, False))
        far = self.bench(mouth={"idle": "clock"})
        self.items = [item(due=self.due(far, 30 * 3600))]
        far.advance(25.0, far.snap("listening"))
        self.assertEqual(self.seen(far, 60.0), [("clock", 14, 30, False)])
        off = self.bench(mouth={"idle": "clock", "alarms": False})
        self.items = [item(due=self.due(off, 3600))]
        off.advance(25.0, off.snap("listening"))
        self.assertEqual(self.seen(off, 60.0), [("clock", 14, 30, False)])

    def test_a_dark_room_gets_one_led_for_a_set_alarm(self):
        b = self.bench(mouth={"idle": "info"})
        b.local = datetime(2026, 11, 22, 23, 30)
        self.items = [item(due=self.due(b, 7 * 3600))]
        b.advance(25.0, b.snap("listening"))
        self.assertEqual(self.seen(b, 60.0), [("alarmdot",)])
        self.assertEqual(sum(row.count(1) if isinstance(row, list) else row.count("1") for row in b.mouth()), 1)

    def test_an_alarm_just_set_is_shown_after_the_conversation_instead_of_the_reply(self):
        b = self.bench()
        b.advance(1.0, b.snap("listening"))
        self.converse(b)
        self.items = [item(due=self.due(b, 17 * 3600))]
        reply = {"text": "Alarm set.", "at": 50.0, "lang": "en-US"}
        b.advance(1.0, b.snap("speaking", last_reply=reply))
        faces = self.seen(b, 8.0, b.snap("listening", last_reply=reply))
        self.assertEqual(faces[0], ("alarm", 7, 30, False, False))
        self.assertNotIn("text", [face[0] for face in faces])
        self.assertEqual(faces[-1], ("blank",))

    def test_a_cancelled_timer_and_a_far_alarm_are_confirmed(self):
        b = self.bench()
        self.items = [item("timer", "t", self.due(b, 3600))]
        b.advance(25.0, b.snap("listening"))
        self.converse(b)
        self.items = []
        faces = self.seen(b, 5.0)
        self.assertEqual(faces[0], ("cancelled", "timer"))
        self.converse(b)
        self.items = [item(due=self.due(b, 3 * 86400))]
        faces = self.seen(b, 7.0)
        self.assertEqual([face[0] for face in faces[:2]], ["date", "alarm"])

    def test_a_confirmation_nobody_could_see_is_dropped(self):
        b = self.bench()
        b.advance(25.0, b.snap("listening"))
        self.items = [item(due=self.due(b, 3600))]
        b.advance(40.0, b.snap("speaking"))
        self.assertNotIn("cancelled", [face[0] for face in self.seen(b, 5.0)])
        self.assertIsNone(b.director._confirm)


class GlyphTests(unittest.TestCase):
    def test_every_alarm_time_fits_the_mouth_whole(self):
        for twelve in (False, True):
            for hour in range(24):
                for snoozed in (False, True):
                    face = glyphs.alarm_face(hour, 59, twelve=twelve, snoozed=snoozed)
                    columns = ["".join(row[x] for row in face.text()) for x in range(face.width)]
                    mark = (glyphs.SNOOZE if snoozed else glyphs.SMALL_BELL)
                    self.assertEqual(face.width, 32)
                    lit = sum(row.count("#") for row in face.text())
                    hours = str(hour % 12 or 12) if twelve else "%02d" % hour
                    digits = glyphs.DIGITS if lit and self._wide(hours, twelve) else glyphs.NARROW
                    expected = sum(r.count("#") for g in [mark, glyphs.COLON] + [digits[c] for c in hours + "59"] for r in g.text())
                    if twelve:
                        expected += sum(r.count("#") for r in glyphs.MERIDIEM["P" if hour >= 12 else "A"].text())
                    self.assertEqual(lit, expected, (hour, twelve, snoozed, columns[:1]))     # nothing cut off

    @staticmethod
    def _wide(hours, twelve):
        width = 5 + 5 * (len(hours) + 2) + 1 + (3 if twelve else 0)
        return width + (len(hours) + 3 + (1 if twelve else 0)) <= 32

    def test_the_two_ringing_frames_differ(self):
        self.assertNotEqual(glyphs.ringing_face(0).text(), glyphs.ringing_face(1).text())
        self.assertNotEqual(glyphs.cancelled_face("timer").text(), glyphs.cancelled_face("alarm").text())


if __name__ == "__main__":
    unittest.main()

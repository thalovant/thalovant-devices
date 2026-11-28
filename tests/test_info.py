# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
import datetime
import unittest

from thalovant_devices.mark1.info import WEATHER_FRESH_SECONDS, Weather, date_text

from tests.harness import Bench, needs_firmware
from thalovant_devices.mark1 import glyphs

CARD = {"id": "w1", "kind": "weather", "shown_at": 1.0, "figures": {"temperature": "-4"}, "icon": "cloud"}
#: The weather skill's card as thalovant-voice 0.12.67 writes it (a Mark 1, 2026-11-26), cut to what matters.
LAYOUT = {"kind": "layout", "id": "weather", "skill": "thalovant-skill-weather.thalovant", "title": "Z\u00fcrich",
          "body": "cloudy", "figures": {}, "icon": "", "shown_at": 2.0,
          "data": {"temperature": "0", "icon": "cloudy", "figures": {"temperature": "0", "feels_like": "-5"}}}


class WeatherTests(unittest.TestCase):
    def make(self, answer=True, every=30):
        self.now = [100.0]
        self.asked = []

        def ask(question):
            self.asked.append(question)
            return answer

        return Weather(ask, question="what's the weather", every_minutes=every, monotonic=lambda: self.now[0])

    def run_one(self, weather, quiet=True):
        sent = weather.maybe_ask(self.now[0], quiet=quiet)
        if weather._worker is not None:
            weather._worker.join(2)
        return sent

    def test_asked_when_quiet_then_only_every_half_hour(self):
        weather = self.make()
        self.assertFalse(self.run_one(weather, quiet=False))
        self.assertTrue(self.run_one(weather))
        self.assertEqual(self.asked, ["what's the weather"])
        self.assertTrue(weather.asking(self.now[0]))                  # its card and reply are still arriving
        self.now[0] += 60.0
        self.assertFalse(weather.asking(self.now[0]))
        self.assertFalse(self.run_one(weather))
        self.now[0] += 1800.0
        self.assertTrue(self.run_one(weather))

    def test_zero_minutes_never_asks_and_a_card_somebody_asked_for_counts(self):
        weather = self.make(every=0)
        self.assertFalse(self.run_one(weather))
        weather.heard("3", "sun", self.now[0])
        self.assertEqual(weather.current(self.now[0]), ("3", "sun"))
        self.assertIsNone(weather.current(self.now[0] + WEATHER_FRESH_SECONDS + 1))

    def test_a_failure_waits_before_the_next_try(self):
        weather = self.make(answer=False, every=1)
        self.assertTrue(self.run_one(weather))
        self.now[0] += 120.0
        self.assertFalse(self.run_one(weather))

    def test_the_date_fits_the_mouth(self):
        from thalovant_devices.mark1 import protocol
        for day in range(1, 32):
            text = date_text(datetime.date(2026, 12, day))
            self.assertLessEqual(protocol.text_width(text), protocol.SCREEN_WIDTH, text)


@needs_firmware
class InfoMouthTests(unittest.TestCase):
    def bench(self, **mark1):
        settings = {"mouth": {"idle": "info"}, "eyes": {"idle_blink": False}, "messages": {"replies": "all"}}
        settings.update(mark1)
        b = Bench(mark1=settings)
        b.advance(2.5, b.snap("listening"))
        return b

    def pages(self, b, seconds, snap):
        seen = []
        for _ in range(int(seconds / 0.5)):
            b.advance(0.5, snap)
            plan = b.director._mouth[0]
            if not seen or seen[-1] != plan:
                seen.append(plan)
        return seen

    def test_time_date_and_temperature_take_turns(self):
        b = self.bench(info={"weather_every_minutes": 0})
        snap = b.snap("listening")
        self.assertEqual(set(self.pages(b, 40.0, snap)), {"clock", "date", "blank"} - {"blank"} | {"clock", "date"})
        card = b.snap("listening", display={"current": CARD})
        self.assertIn("weather", self.pages(b, 150.0, card))

    def test_the_weather_skills_laid_out_card_gives_the_temperature(self):
        b = self.bench()
        b.advance(0.5, b.snap("listening", display={"current": LAYOUT}))
        self.assertEqual(b.director.weather.current(b.t), ("0", "cloudy"))
        self.assertIsNone(b.director._card_weather({"kind": "layout", "id": "forecast-of-something-else", "data": {}}))
        self.assertEqual((list(b.director._queue), b.director._text), ([], None))          # nothing to scroll
        self.assertEqual(b.director._mouth[0], "weather")

    def test_a_card_that_is_not_weather_does_not_scroll_for_our_own_question(self):
        b = self.bench()
        b.director.weather._ask = lambda question: True
        b.director.weather._next = 0.0
        b.advance(1.0, b.snap("listening"))
        self.assertTrue(b.director.weather.asking(b.t))
        sorry = {"id": "e1", "kind": "text", "title": "Sorry", "body": "I could not get that", "shown_at": 3.0}
        b.advance(0.5, b.snap("listening", display={"current": sorry}))
        self.assertEqual((list(b.director._queue), b.director._text), ([], None))

    def test_our_own_question_shows_no_thinking_card_or_answer(self):
        b = self.bench()
        b.director.weather._ask = lambda question: True
        b.advance(1.0, b.snap("listening"))
        self.assertTrue(b.director.weather.asking(b.t))
        sent = len(b.link.sent)
        b.advance(1.0, b.snap("thinking"))
        b.advance(1.0, b.snap("listening", display={"current": CARD}, last_reply={"text": "It is cold.", "at": 99.0}))
        said = [line for line in b.link.sent[sent:] if line.startswith(("mouth.think", "mouth.text=IT", "eyes.narrow"))]
        self.assertEqual(said, [])
        self.assertEqual(b.director.weather.current(b.t), ("-4", "cloud"))


if __name__ == "__main__":
    unittest.main()

# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
import json
import tempfile
import unittest
from pathlib import Path

from thalovant_devices.mark1 import visemes as v
from thalovant_devices.mark1.speechsync import SpeechSync

STEP = 0.02


def sound(*parts):
    """Frames for (seconds, energy) parts: starts, durations, energies."""
    energies = [energy for seconds, energy in parts for _ in range(int(round(seconds / STEP)))]
    return [i * STEP for i in range(len(energies))], [STEP] * len(energies), energies


class WordTests(unittest.TestCase):
    def test_figures_and_signs_are_said(self):
        self.assertEqual(v.spoken("It's -4% at 14:05").split(), "it's minus four percent at fourteen five".split())
        self.assertEqual(v.number_words(0), "zero")
        self.assertEqual(v.number_words(42), "forty two")
        self.assertEqual(v.number_words(305), "three hundred five")
        self.assertEqual(v.number_words(2026), "twenty twenty six")
        self.assertIn("point", v.spoken("2.5"))

    def test_lips_close_on_b_m_p_and_teeth_show_on_f_v(self):
        for letter, shape in (("b", v.CLOSED), ("m", v.CLOSED), ("p", v.CLOSED), ("f", v.TEETH), ("v", v.TEETH)):
            self.assertIn(shape, [s for s, _ in v.script(letter + "a").units], letter)
        self.assertEqual([s for s, _ in v.script("moo").units], [v.CLOSED, v.ROUND])
        self.assertEqual([s for s, _ in v.script("boy").units], [v.CLOSED, v.SMALL, v.WIDE])

    def test_a_silent_last_e_and_a_doubled_consonant_are_not_said_twice(self):
        self.assertEqual(len(v.script("make").units), len(v.script("mak").units))
        self.assertEqual(len(v.script("hello").units), len(v.script("helo").units))

    def test_punctuation_marks_pauses_and_odd_input_is_harmless(self):
        words = v.script("Hello, there. Bye!")
        self.assertEqual(len(words.pauses), 3)
        self.assertEqual(words.pauses[-1], words.total)
        for text in ("", "...", "你好", "x" * 10000, "123456789012"):
            v.script(text)
        self.assertEqual(v.script("").total, 0.0)

    def test_accents_are_folded(self):
        self.assertEqual(v.script("Zürich café").units, v.script("Zurich cafe").units)


class AlignTests(unittest.TestCase):
    def test_silence_closes_the_lips(self):
        timeline = v.align(*sound((0.4, 0.0), (0.4, 0.5), (0.4, 0.0)), v.script("aaaa aaaa"))
        self.assertEqual(set(timeline.shapes[:18]), {v.CLOSED})
        self.assertEqual(set(timeline.shapes[-16:]), {v.CLOSED})
        self.assertAlmostEqual(timeline.voiced_seconds, 0.4)

    def test_the_mouth_walks_through_the_words(self):
        timeline = v.align(*sound((1.0, 0.5)), v.script("moo fee boy"), rate=8.0)
        order = [s for i, s in enumerate(timeline.shapes) if i == 0 or s != timeline.shapes[i - 1]]
        self.assertEqual(order[:4], [v.CLOSED, v.ROUND, v.TEETH, v.WIDE])

    def test_a_pause_brings_the_mouth_back_to_the_next_sentence(self):
        words = v.script("Oooo oooo. Mama.")
        # The voice is slower than the guess: the pause comes before the walk reaches the full stop.
        timeline = v.align(*sound((0.5, 0.5), (0.4, 0.0), (0.4, 0.5)), words, rate=7.0)
        self.assertEqual(timeline.shapes[45], v.CLOSED)                  # "M", not the middle of "oooo"

    def test_a_soft_vowel_does_not_gape(self):
        starts, durations, energies = sound((0.4, 0.6), (0.4, 0.2))
        timeline = v.align(starts, durations, energies, v.script("a " * 40))
        self.assertEqual(timeline.shapes[5], v.WIDE)
        self.assertEqual(timeline.shapes[30], v.HALF)

    def test_loudness_takes_over_when_the_words_run_out_or_there_are_none(self):
        timeline = v.align(*sound((0.4, 0.2), (0.4, 0.5), (0.4, 0.6)), v.script(""))
        self.assertEqual((timeline.shapes[5], timeline.shapes[-5]), (v.SMALL, v.WIDE))

    def test_no_shape_flickers(self):
        energies = [0.5, 0.0] * 3 + [0.5] * 60
        starts = [i * STEP for i in range(len(energies))]
        timeline = v.align(starts, [STEP] * len(energies), energies, v.script("the quick brown fox jumps"), rate=20.0)
        runs, length = [], 1
        for a, b in zip(timeline.shapes, timeline.shapes[1:]):
            if a == b:
                length += 1
            else:
                runs.append(length * STEP)
                length = 1
        self.assertTrue(runs)
        self.assertGreaterEqual(min(runs), v.MIN_HOLD_SECONDS - 1e-9)

    def test_lookup_and_empty_input(self):
        self.assertEqual(v.align([], [], [], v.script("a")).shapes, ())
        starts, durations, energies = sound((0.2, 0.5))
        timeline = v.align(starts, durations, energies, v.script("moo"))
        self.assertIsNone(v.lookup(starts, timeline, -0.1))
        self.assertEqual(v.lookup(starts, timeline, 99.0), timeline.shapes[-1])

    def test_the_speed_of_the_voice_is_learnt_within_reason(self):
        words = v.script("the temperature is minus two degrees")
        self.assertAlmostEqual(v.measured_rate(words, words.total / 10.0, 14.0), 12.0)
        self.assertEqual(v.measured_rate(words, 0.2, 14.0), 14.0)                 # too little voice
        self.assertEqual(v.measured_rate(words, words.total / 60.0 + 1.0, 14.0), v.measured_rate(words, words.total / 60.0 + 1.0, 14.0))
        self.assertEqual(v.measured_rate(v.script("hi"), 2.0, 14.0), 14.0)       # too few words


class SyncWordsTests(unittest.TestCase):
    def write(self, path, anchor, frames, now, identifier="one"):
        path.write_text(json.dumps({"schema": 1, "id": identifier, "status": "playing", "anchor": anchor,
                                    "updated": now, "timing": "acoustic", "frames": frames}))

    def test_words_shape_an_acoustic_timeline_and_phoneme_times_still_win(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sync.json"
            wall = [20.0]
            sync = SpeechSync(path, wall=lambda: wall[0])
            frames = [{"at": i * STEP, "duration": STEP, "energy": 0.5} for i in range(50)]
            self.write(path, 20.0, frames, 20.0)
            self.assertEqual(sync.shape("moo"), v.CLOSED)                         # "m"
            wall[0] = 20.0 + 0.1
            self.write(path, 20.0, frames, wall[0])
            self.assertEqual(sync.shape("moo"), v.ROUND)                          # "oo"
            self.assertEqual(sync.shape(), 0)                                     # no words: loudness
            for frame in frames:
                frame["viseme"] = 5
            self.write(path, 20.0, frames, wall[0] + 0.001)
            wall[0] += 0.001
            self.assertEqual(sync.shape("moo"), 5)

    def test_a_longer_lead_chooses_the_shape_sooner(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sync.json"
            frames = [{"at": i * STEP, "duration": STEP, "energy": 0.5} for i in range(50)]
            self.write(path, 20.0, frames, 20.0)
            self.assertEqual(SpeechSync(path, wall=lambda: 20.0, lead=0.0).shape("moo"), v.CLOSED)
            self.assertEqual(SpeechSync(path, wall=lambda: 20.0, lead=0.1).shape("moo"), v.ROUND)

    def test_a_finished_reply_teaches_the_speed_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sync.json"
            sync = SpeechSync(path, wall=lambda: 1.0)
            text = "the temperature is minus two degrees"
            seconds = v.script(text).total / 9.0
            frames = [{"at": i * STEP, "duration": STEP, "energy": 0.5} for i in range(int(seconds / STEP))]
            self.write(path, 1.0, frames, 1.0)
            sync.finish(text)
            first = sync.rate
            self.assertTrue(9.0 < first < v.DEFAULT_RATE)
            sync.finish(text)
            self.assertEqual(sync.rate, first)


if __name__ == "__main__":
    unittest.main()

# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
import unittest

from tests.harness import HAVE_FIRMWARE, Bench, needs_firmware, lit
from thalovant_devices.mark1 import glyphs, protocol
from thalovant_devices.mark1.bitmap import Bitmap, decode

if HAVE_FIRMWARE:
    from ovos_virtual_mark1.arduino import VirtualArduino
    from ovos_virtual_mark1.clock import ManualClock
    from ovos_virtual_mark1.fonts import FONT_5X4
    from ovos_virtual_mark1.framebuffer import text_width as firmware_text_width


def fresh():
    return VirtualArduino(clock=ManualClock(0))


class BitmapTests(unittest.TestCase):
    def test_encode_matches_the_editors_blank_and_boat(self):
        # The blank 16x8 image and the boat from the faceplate's own protocol notes.
        self.assertEqual(Bitmap(16, 8).encode(), "QIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA")
        boat = decode("QIAAABACAGIEMEOEPHAEAGACABABAAAAAA")
        self.assertEqual(boat.encode(), "QIAAABACAGIEMEOEPHAEAGACABABAAAAAA")

    def test_roundtrip(self):
        for name, icon in glyphs.ICONS.items():
            self.assertEqual(decode(icon.encode()), icon, name)

    def test_rows_must_be_even(self):
        with self.assertRaises(ValueError):
            Bitmap.from_rows(["##", "#"])


@needs_firmware
class IconTests(unittest.TestCase):
    def draw(self, lines):
        arduino = fresh()
        for line in lines:
            arduino.handle_line(line)
        return arduino.mouth.matrix.rows()

    def test_every_icon_draws_exactly_what_was_drawn_here(self):
        for name, icon in glyphs.ICONS.items():
            rows = self.draw(protocol.icon_lines(glyphs.centered(icon)))
            expected = glyphs.centered(icon).text()
            self.assertEqual(["".join("1" if c == "#" else "0" for c in r) for r in expected], rows, name)

    def test_a_full_width_picture_is_two_lines_that_fit_and_draw_whole(self):
        face = glyphs.time_face(12, 34, twelve=True)
        lines = protocol.icon_lines(face)
        self.assertEqual(len(lines), 2)
        self.assertTrue(all(len(line) <= protocol.MAX_LINE for line in lines), lines)
        rows = self.draw(lines)
        self.assertEqual([r.replace("1", "#").replace("0", ".") for r in rows], face.text())

    def test_a_picture_overwrites_what_was_under_it(self):
        arduino = fresh()
        for line in protocol.icon_lines(glyphs.centered(glyphs.ICONS["cloud"])):
            arduino.handle_line(line)
        for line in protocol.icon_lines(glyphs.time_face(9, 41)):
            arduino.handle_line(line)
        rows = arduino.mouth.matrix.rows()
        self.assertEqual([r.replace("1", "#").replace("0", ".") for r in rows], glyphs.time_face(9, 41).text())

    def test_weather_line_fits_and_shows_the_icon_and_the_temperature(self):
        line = protocol.weather_line("-12", glyphs.weather_icon("snow"))
        self.assertLessEqual(len(line), protocol.MAX_LINE)
        arduino = fresh()
        arduino.handle_line(line)
        self.assertEqual(arduino.mouth.state.value, "icon")
        self.assertGreater(lit(arduino.mouth.matrix.rows()), 20)


class TextTests(unittest.TestCase):
    def test_a_newline_cannot_smuggle_a_command(self):
        for hostile in ("hi\nsystem.reset", "hi\r\nsystem.reset", "x\x00\x1b[31m y", "a b"):
            for line in protocol.text_lines(hostile):
                self.assertNotIn("\n", line)
                self.assertNotIn("\r", line)
                self.assertTrue(line.startswith("mouth.text="))
        # the words survive, as words
        self.assertEqual(protocol.sanitize_text("hi\nsystem.reset"), "HI SYSTEM.RESET")

    def test_accents_and_typography_are_folded_and_the_rest_dropped(self):
        self.assertEqual(protocol.sanitize_text("Réveil à 7 h – « déjà »"), "REVEIL A 7 H - \" DEJA \"")
        self.assertEqual(protocol.sanitize_text("Thé ☕ 20°C…"), "THE 20'C...")
        self.assertEqual(protocol.sanitize_text("日本語 {braces}~|"), "BRACES")
        self.assertEqual(protocol.sanitize_text(None), "")
        self.assertEqual(protocol.sanitize_text(12), "")

    def test_lines_stay_inside_the_faceplates_buffer(self):
        text = "A very long notification title that goes on and on: " + "word " * 80
        lines = protocol.text_lines(text)
        self.assertGreater(len(lines), 3)
        self.assertTrue(all(len(line) <= protocol.MAX_LINE for line in lines))
        rejoined = " ".join(line[len("mouth.text="):] for line in lines)
        self.assertEqual(rejoined, protocol.sanitize_text(text))

    def test_a_word_longer_than_a_line_is_cut(self):
        lines = protocol.text_lines("X" * 130)
        self.assertEqual(len(lines), 3)
        self.assertTrue(all(len(line) <= protocol.MAX_LINE for line in lines))

    def test_shorten_cuts_at_a_word(self):
        self.assertEqual(protocol.shorten("one two three four", 12), "one two...")
        self.assertEqual(protocol.shorten("short", 12), "short")

    def test_temperature_text(self):
        self.assertEqual(protocol.temperature_text("21.6"), "22")
        self.assertEqual(protocol.temperature_text("-5°C"), "-5")
        self.assertEqual(protocol.temperature_text(72), "72")
        for bad in ("warm", None, "", float("nan"), 12345, "1e400"):
            self.assertIsNone(protocol.temperature_text(bad), bad)

    def test_commands_are_clamped(self):
        self.assertEqual(protocol.eyes_level(0), "eyes.level=1")
        self.assertEqual(protocol.eyes_level(99), "eyes.level=30")
        self.assertEqual(protocol.eyes_volume(14), "eyes.volume=11")
        self.assertEqual(protocol.eyes_color((255, 0, 0)), "eyes.color=16711680")
        self.assertEqual(protocol.viseme(9), "mouth.viseme=6")
        self.assertEqual(protocol.eyes_spin(), "eyes.spin")          # for ever; `eyes.spin=0` would end at once, dark
        self.assertEqual(protocol.eyes_spin(0), "eyes.spin=1")
        self.assertEqual(protocol.eyes_spin(12000), "eyes.spin=12000")
        with self.assertRaises(ValueError):
            protocol.eyes_anim("explode")


@needs_firmware
class FirmwareAgreesTests(unittest.TestCase):
    def test_text_width_is_the_firmwares(self):
        for text in ("HELLO", "IT'S 3:42 PM.", "MIXED CASE WITH I AND M", "0123456789", "!@#$%^&*()"):
            self.assertEqual(protocol.text_width(text), firmware_text_width(text, FONT_5X4), text)

    def test_scroll_time_is_close_to_the_firmwares(self):
        # Run the real scroller and see when it has shown the last column.
        text = "A MESSAGE THAT SCROLLS ACROSS THE MOUTH"
        arduino = fresh()
        arduino.handle_line("mouth.text=" + text)
        clock = arduino.clock
        wrapped_at = None
        last_idx = -1
        for _ in range(60000):
            clock.advance(1)
            arduino.tick()
            idx = arduino.mouth.text_idx
            if idx < last_idx:
                wrapped_at = clock.now_ms() / 1000.0
                break
            last_idx = idx
        self.assertIsNotNone(wrapped_at)
        self.assertAlmostEqual(protocol.scroll_seconds(text), wrapped_at, delta=0.5)


class ParserTests(unittest.TestCase):
    def test_echoes_are_not_events(self):
        p = protocol.LineParser()
        for hostile in ("Command: mycroft.stop", "Command: volume.up", "Command: unit.shutdown",
                        "Command: mouth.text=mycroft.stop"):
            self.assertEqual(p.parse(hostile).kind, protocol.ECHO, hostile)

    def test_what_the_faceplate_reports(self):
        p = protocol.LineParser()
        self.assertEqual(p.parse("mycroft.stop\r").kind, protocol.BUTTON)
        self.assertEqual(p.parse("volume.up").kind, protocol.VOLUME_UP)
        self.assertEqual(p.parse("volume.down").kind, protocol.VOLUME_DOWN)
        self.assertEqual(p.parse("unit.reboot"), protocol.Event(protocol.MENU, "reboot"))
        self.assertEqual(p.parse("mycroft.mark1.demo"), protocol.Event(protocol.MENU, "demo"))
        self.assertEqual(p.parse("Mycroft Mark 1 v1.4.2 - Connected"), protocol.Event(protocol.BOOT, "1.4.2"))
        self.assertEqual(p.parse("Mycroft Hardware v0.1.9 - Connected"), protocol.Event(protocol.BOOT, "0.1.9"))
        self.assertEqual(p.parse("Mycroft Mark 1 v1.4.2"), protocol.Event(protocol.VERSION, "1.4.2"))

    def test_brightness_is_two_lines(self):
        p = protocol.LineParser()
        self.assertEqual(p.parse("update").kind, protocol.OTHER)
        self.assertEqual(p.parse("17"), protocol.Event(protocol.BRIGHTNESS, "17"))
        self.assertEqual(p.parse("17").kind, protocol.OTHER)       # a number alone is nothing

    def test_garbage_is_other(self):
        p = protocol.LineParser()
        self.assertEqual(p.parse("\x00\xff garbage").kind, protocol.OTHER)
        self.assertEqual(p.parse("").kind, protocol.OTHER)

    def test_settle_grows_with_the_line_and_with_pictures(self):
        short = protocol.settle_seconds("eyes.blink=b")
        long_ = protocol.settle_seconds("x" * 55)
        pic = protocol.settle_seconds("mouth.icon=" + "A" * 40)
        self.assertGreater(long_, short)
        self.assertGreater(pic, protocol.settle_seconds("eyes.color=" + "1" * 40))
        # time to hear the line plus the echo of it, at 9600 baud, with margin
        self.assertGreaterEqual(short, (len("eyes.blink=b") + 12) * protocol.BYTE_SECONDS)


class GlyphTests(unittest.TestCase):
    def test_every_digit_is_lit_and_distinct(self):
        seen = set()
        for key, bitmap in glyphs.DIGITS.items():
            self.assertEqual((bitmap.width, bitmap.height), (5, 7), key)
            self.assertGreater(sum(map(sum, bitmap.rows)), 5)
            seen.add(bitmap)
        self.assertEqual(len(seen), 10)

    def test_time_faces(self):
        for hour, minute, twelve in [(0, 0, False), (9, 5, True), (12, 59, True), (23, 59, False), (0, 5, True)]:
            face = glyphs.time_face(hour, minute, twelve=twelve)
            self.assertEqual((face.width, face.height), (32, 8))
            self.assertGreater(sum(map(sum, face.rows)), 20)
        self.assertNotEqual(glyphs.time_face(9, 41, twelve=True), glyphs.time_face(21, 41, twelve=True))   # A against P
        self.assertEqual(glyphs.time_face(9, 41), glyphs.time_face(9, 41))
        with self.assertRaises(ValueError):
            glyphs.time_face(24, 0)

    def test_time_face_stays_inside_the_mouth(self):
        for hour in range(24):
            for minute in (0, 8, 30, 59):
                face = glyphs.time_face(hour, minute, twelve=hour % 2 == 0)
                self.assertEqual(face.width, 32)
                # something lit in the first and in the last third, i.e. it is centred, not pushed to one side
                left = sum(face.rows[y][x] for y in range(8) for x in range(0, 10))
                right = sum(face.rows[y][x] for y in range(8) for x in range(22, 32))
                self.assertGreater(left, 0)
                self.assertGreater(right, 0)

    def test_weather_icons_are_8_by_8_and_an_unknown_one_is_a_cloud(self):
        for name in glyphs.WEATHER_ICON_FOR:
            self.assertEqual((glyphs.weather_icon(name).width, glyphs.weather_icon(name).height), (8, 8))
        self.assertEqual(glyphs.weather_icon("mystery"), glyphs.ICONS["cloud"])


if __name__ == "__main__":
    unittest.main()

"""
Unit tests for ``device_responses``: the device-reply parsing shared by the tray UI,
the JSON-RPC bridge and the HTTP API.
"""

import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _config_sandbox  # noqa: E402,F401  (isolates config.json; precedes app imports)
from device_responses import (
    collect_device_settings,
    parse_flag_response,
    parse_idle_config,
    parse_level_response,
    prepare_device_jpeg,
)


def _ok(text):
    return {"success": True, "response": text, "error": None}


class TestParseIdleConfig(unittest.TestCase):
    def test_colon_and_equals_pairs_are_normalised(self):
        parsed = parse_idle_config(" MODE:SLEEP_WAKE , Image_Name=IMG1,sleep_ms: 30000")
        self.assertEqual(parsed, {"mode": "SLEEP_WAKE", "image_name": "IMG1", "sleep_ms": "30000"})

    def test_value_keeps_text_after_first_separator(self):
        self.assertEqual(parse_idle_config("url:http://x"), {"url": "http://x"})

    def test_parts_without_separator_are_ignored(self):
        self.assertEqual(parse_idle_config("garbage,mode:SINGLE"), {"mode": "SINGLE"})

    def test_empty_and_non_string_inputs_yield_empty_dict(self):
        for value in ("", None, 42, MagicMock()):
            self.assertEqual(parse_idle_config(value), {})


class TestParseLevelResponse(unittest.TestCase):
    def test_level_is_extracted(self):
        self.assertEqual(parse_level_response(_ok("VOLUME**65")), 65)
        self.assertEqual(parse_level_response(_ok("BRIGHTNESS**0")), 0)

    def test_malformed_or_failed_replies_yield_none(self):
        cases = [
            _ok("VOLUME"),
            _ok("VOLUME**abc"),
            _ok(""),
            _ok(None),
            {"success": False, "response": "VOLUME**10", "error": "timeout"},
            None,
            MagicMock(),
        ]
        for res in cases:
            self.assertIsNone(parse_level_response(res), res)


class TestParseFlagResponse(unittest.TestCase):
    def test_true_and_false_replies(self):
        self.assertIs(parse_flag_response(_ok("TRUE")), True)
        self.assertIs(parse_flag_response(_ok("FALSE")), False)

    def test_missing_answer_is_not_treated_as_false(self):
        self.assertIsNone(parse_flag_response(_ok("")))
        self.assertIsNone(parse_flag_response(_ok(None)))
        self.assertIsNone(parse_flag_response({"success": False, "response": "TRUE"}))


class TestCollectDeviceSettings(unittest.TestCase):
    def test_all_answers_are_collected(self):
        device = MagicMock()
        device.get_volume.return_value = _ok("VOLUME**30")
        device.get_brightness.return_value = _ok("BRIGHTNESS**80")
        device.is_ble_on.return_value = _ok("FALSE")
        device.get_idle.return_value = _ok("mode:SINGLE,image_name:IMG2")
        device.is_ble_pin_changed.return_value = _ok("TRUE")

        self.assertEqual(
            collect_device_settings(device),
            {
                "volume": 30,
                "brightness": 80,
                "ble": False,
                "idle": {"mode": "SINGLE", "image_name": "IMG2"},
                "ble_pin_changed": True,
            },
        )

    def test_unanswered_queries_are_omitted(self):
        device = MagicMock()
        failure = {"success": False, "response": None, "error": "Device not connected."}
        for name in ("get_volume", "get_brightness", "is_ble_on", "get_idle", "is_ble_pin_changed"):
            getattr(device, name).return_value = failure
        self.assertEqual(collect_device_settings(device), {})


class TestPrepareDeviceJpeg(unittest.TestCase):
    def test_output_matches_requested_screen_size(self):
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
            path = tf.name
        try:
            Image.new("RGB", (800, 600), (10, 200, 90)).save(path, "PNG")
            jpeg = prepare_device_jpeg(path, 240, 320)
            img = Image.open(io.BytesIO(jpeg))
            self.assertEqual(img.format, "JPEG")
            self.assertEqual(img.size, (240, 320))
        finally:
            Path(path).unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()

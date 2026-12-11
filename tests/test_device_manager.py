"""
Tests for device_manager.py
"""
import sys
import os
import unittest
from unittest.mock import MagicMock, patch

# Add project root to sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _config_sandbox  # noqa: E402,F401  (isolates config.json; precedes app imports)
from device_manager import (
    DeviceManager,
    compress_jpeg_for_device,
    get_device_capabilities,
    resolve_screen_dimensions,
)


class TestDeviceManagerHelpers(unittest.TestCase):

    def setUp(self):
        self.device = DeviceManager()

    def test_extract_device_id_valid(self):
        self.assertEqual(self.device._extract_device_id("NIZIPOS_B31"), "NIZIPOSB31")
        self.assertEqual(self.device._extract_device_id("NIZI_POS_B30"), "NIZIPOSB30")
        self.assertEqual(self.device._extract_device_id("nizipos_b32"), "NIZIPOSB32")
        self.assertEqual(self.device._extract_device_id("nizi_pos_b33"), "NIZIPOSB33")
        self.assertEqual(self.device._extract_device_id("NIZIPOSB32"), "NIZIPOSB32")
        self.assertEqual(self.device._extract_device_id("NIZI-POS-B30"), "NIZIPOSB30")
        self.assertEqual(self.device._extract_device_id("DEVICE_ID: NIZIPOSB33"), "NIZIPOSB33")

    def test_extract_device_id_invalid(self):
        self.assertIsNone(self.device._extract_device_id(""))
        self.assertIsNone(self.device._extract_device_id(None))
        self.assertIsNone(self.device._extract_device_id("OTHER_DEVICE"))

    def test_model_property(self):
        self.device._device_id = "NIZIPOSB32"
        self.assertEqual(self.device.model, "B32")
        self.device._device_id = None
        self.assertIsNone(self.device.model)

    def test_read_device_id_drains_leading_lines(self):
        ser = MagicMock()
        ser.in_waiting = 12
        ser.readline.side_effect = [b"\r\n", b"BOOT_OK\r\n", b"NIZIPOSB32\r\n"]
        dev_id, raw = self.device._read_device_id_from_serial(ser)
        self.assertEqual(dev_id, "NIZIPOSB32")
        self.assertEqual(raw, "NIZIPOSB32")

    def test_model_screen_and_buzzer_capabilities(self):
        for model in ("B30", "B31"):
            caps = get_device_capabilities(f"NIZI_POS_{model}")
            self.assertEqual(caps["size"], (240, 320))
            self.assertEqual(caps["screen_index"], 0)
            self.assertEqual(caps["has_buzzer"], model == "B30")

        for model in ("B32", "B33"):
            caps = get_device_capabilities(f"NIZIPOS{model}")
            self.assertEqual(caps["size"], (320, 480))
            self.assertEqual(caps["screen_index"], 1)
            self.assertEqual(caps["has_buzzer"], model == "B32")

        self.assertIsNone(get_device_capabilities("UNKNOWN"))

    def test_resolve_screen_dimensions_and_jpeg_compression(self):
        import io
        from PIL import Image

        self.assertEqual(resolve_screen_dimensions("B30/B31 (240×320)"), (240, 320))
        self.assertEqual(resolve_screen_dimensions("B32/B33 (320×480)"), (320, 480))
        self.assertEqual(resolve_screen_dimensions("320x480", cap_bounds=(10, 800)), (320, 480))
        self.assertEqual(resolve_screen_dimensions("240x320", cap_bounds=(10, 800)), (240, 320))

        buf = io.BytesIO()
        Image.new("RGBA", (640, 480), (15, 90, 200, 255)).save(buf, format="PNG")
        out = compress_jpeg_for_device(buf.getvalue(), 320, 480)
        self.assertLessEqual(len(out), 30 * 1024)
        self.assertEqual(Image.open(io.BytesIO(out)).size, (320, 480))


class TestDeviceManagerCommands(unittest.TestCase):

    def setUp(self):
        self.device = DeviceManager()
        self.device.send_command = MagicMock(return_value={"success": True, "error": None})

    def test_send_idle(self):
        self.device.send_idle()
        self.device.send_command.assert_called_with("IDLE")

    def test_send_text(self):
        self.device.send_text("Hello", "World", "Test")
        self.device.send_command.assert_called_with("TEXT**Hello**World**Test")

    def test_send_qr(self):
        self.device.send_qr("Rs. 100", "Scan to pay", "https://yarsa.tech")
        self.device.send_command.assert_called_with("QR**Rs. 100**Scan to pay**https://yarsa.tech")

    def test_send_wait(self):
        self.device.send_wait("Rs. 100", "Processing...")
        self.device.send_command.assert_called_with("WAIT**Rs. 100**Processing...")

    def test_send_pass(self):
        self.device.send_pass("Success", "Payment OK")
        self.device.send_command.assert_called_with("PASS**Success**Payment OK")

    def test_send_fail(self):
        self.device.send_fail("Rs. 100", "Failed")
        self.device.send_command.assert_called_with("FAIL**Rs. 100**Failed")

    def test_send_warn(self):
        self.device.send_warn("Warning", "Attention")
        self.device.send_command.assert_called_with("WARN**Warning**Attention")

    def test_send_info(self):
        self.device.send_info("Info", "Details")
        self.device.send_command.assert_called_with("INFO**Info**Details")

    def test_send_reset(self):
        self.device.send_reset()
        self.device.send_command.assert_called_with("RESET")

    def test_send_format(self):
        self.device.send_format()
        self.device.send_command.assert_called_with("FORMAT")

    def test_send_wake(self):
        self.device.send_wake()
        self.device.send_command.assert_called_with("WAKE")

    def test_set_volume(self):
        self.device.set_volume(80)
        self.device.send_command.assert_called_with("VOLUME**80")

    def test_set_brightness(self):
        self.device.set_brightness(50)
        self.device.send_command.assert_called_with("BRIGHTNESS**50")

    def test_set_screentime(self):
        self.device.set_screentime(120)
        self.device.send_command.assert_called_with("SCREENTIME**120")

    def test_set_timeout(self):
        # set_timeout takes milliseconds natively
        self.device.set_timeout(300000, 20000)
        self.device.send_command.assert_called_with("TIMEOUT**300000**20000")

    def test_activate_buzzer(self):
        self.device.activate_buzzer(1)
        self.device.send_command.assert_called_with("ACTIVATE_BUZZER**1")
        self.device.activate_buzzer(0)
        self.device.send_command.assert_called_with("ACTIVATE_BUZZER**0")

    def test_set_ble(self):
        self.device.set_ble(True)
        self.device.send_command.assert_called_with("DO_BLE_MODE_ENABLE")
        self.device.set_ble(False)
        self.device.send_command.assert_called_with("BLE_OFF")

    def test_set_idle_single(self):
        self.device.set_idle_single("IMG1")
        self.device.send_command.assert_called_with("IDLE_SINGLE**IMG1")

    def test_set_idle_cycle(self):
        self.device.set_idle_cycle("IMG1", 30000, "IMG2", 60000)
        self.device.send_command.assert_called_with("IDLE_CYCLE**IMG1**30000**IMG2**60000")

    def test_set_idle_sleep(self):
        self.device.set_idle_sleep("IMG1", 45000)
        self.device.send_command.assert_called_with("IDLE_SLEEP**IMG1**45000")
        
        # Test minimum limit clamp (30000 ms)
        self.device.set_idle_sleep("IMG1", 15000)
        self.device.send_command.assert_called_with("IDLE_SLEEP**IMG1**30000")

    def test_set_idle_sleep_wake(self):
        self.device.set_idle_sleep_wake("IMG1", 45000, 150000)
        self.device.send_command.assert_called_with("IDLE_SLEEP_WAKE**IMG1**45000**150000")

        # Test minimum limit clamp (30000 ms)
        self.device.set_idle_sleep_wake("IMG1", 20000, 150000)
        self.device.send_command.assert_called_with("IDLE_SLEEP_WAKE**IMG1**30000**150000")

    def test_get_volume(self):
        self.device.get_volume()
        self.device.send_command.assert_called_with("GET_VOLUME")

    def test_get_brightness(self):
        self.device.get_brightness()
        self.device.send_command.assert_called_with("GET_BRIGHTNESS")

    def test_is_ble_on(self):
        self.device.is_ble_on()
        self.device.send_command.assert_called_with("IS_BLE_ON")

    def test_get_idle(self):
        self.device.get_idle()
        self.device.send_command.assert_called_with("GET_IDLE")

    def test_get_expected_ack(self):
        # Reset mocks to test actual implementation of helper
        self.device.send_command = MagicMock()
        
        self.assertEqual(self.device._get_expected_ack("IDLE_SINGLE"), "MODE_SINGLE_OK")
        self.assertEqual(self.device._get_expected_ack("IDLE_CYCLE"), "MODE_CYCLE_OK")
        self.assertEqual(self.device._get_expected_ack("IDLE_SLEEP"), "MODE_SLEEP_OK")
        self.assertEqual(self.device._get_expected_ack("IDLE_SLEEP_WAKE"), "MODE_SLEEP_WAKE_OK")
        self.assertIsNone(self.device._get_expected_ack("DEVICE_ID"))
        self.assertEqual(self.device._get_expected_ack("RESET"), "RESET_OK")
        self.assertEqual(self.device._get_expected_ack("VOLUME**80"), "VOLUME_OK")
        self.assertEqual(self.device._get_expected_ack("PASS**SUCCESS**OK"), "PASS_OK")
        # BLE PIN management commands should return None (query/variable response)
        self.assertIsNone(self.device._get_expected_ack("IS_BLE_PIN_CHANGED"))
        self.assertIsNone(self.device._get_expected_ack("BLE_CHG_PIN"))
        self.assertIsNone(self.device._get_expected_ack("BLE_RESET_PIN"))
        self.assertEqual(
            self.device._get_expected_ack("DO_BLE_MODE_ENABLE"),
            "BLE_ON_OK"
        )


class TestDeviceManagerBlePinCommands(unittest.TestCase):

    def setUp(self):
        self.device = DeviceManager()
        self.device.send_command = MagicMock(return_value={"success": True, "error": None})

    def test_is_ble_pin_changed(self):
        self.device.is_ble_pin_changed()
        self.device.send_command.assert_called_with("IS_BLE_PIN_CHANGED")

    def test_change_ble_pin(self):
        self.device.change_ble_pin("1234", "5678")
        self.device.send_command.assert_called_with("BLE_CHG_PIN**1234**5678")

    def test_reset_ble_pin(self):
        self.device.reset_ble_pin()
        self.device.send_command.assert_called_with("BLE_RESET_PIN")


class TestSerialFrameValidation(unittest.TestCase):

    def test_valid_commands(self):
        from device_manager import validate_serial_frame
        self.assertEqual(validate_serial_frame("QR**100**scan**payload"), "QR**100**scan**payload")
        self.assertEqual(validate_serial_frame("IDLE"), "IDLE")
        self.assertEqual(validate_serial_frame("PASS**Success**Done"), "PASS**Success**Done")
        self.assertEqual(validate_serial_frame("VOLUME**50"), "VOLUME**50")

    def test_control_character_injection_rejected(self):
        from device_manager import validate_serial_frame
        with self.assertRaises(ValueError):
            validate_serial_frame("QR**100\nFORMAT**payload")
        with self.assertRaises(ValueError):
            validate_serial_frame("QR**100\rRESET**payload")
        with self.assertRaises(ValueError):
            validate_serial_frame("QR**100\x00malicious")

    def test_unpermitted_verb_rejected(self):
        from device_manager import validate_serial_frame
        with self.assertRaises(ValueError):
            validate_serial_frame("UNAPPROVED_VERB**arg1")
        with self.assertRaises(ValueError):
            validate_serial_frame("DROP_DATABASE")

    def test_oversized_field_rejected(self):
        from device_manager import validate_serial_frame
        huge_field = "A" * 1025
        with self.assertRaises(ValueError):
            validate_serial_frame(f"QR**100**{huge_field}")

    def test_send_command_returns_error_on_invalid_frame(self):
        dev = DeviceManager()
        res = dev.send_command("EVIL_VERB**inject\nFORMAT")
        self.assertFalse(res["success"])
        self.assertIn("error", res)
        self.assertIsNotNone(res["error"])


if __name__ == "__main__":
    unittest.main()

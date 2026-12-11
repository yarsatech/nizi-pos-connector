"""
Comprehensive End-to-End Automated QA Test Suite for all 7 Stacked Pages and UI controls in TrayFlyout.
Verifies page index alignment, widget initialization, dynamic interactions, and error-free operation.
"""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from PyQt6.QtWidgets import QApplication, QLineEdit, QTextEdit, QSlider, QPushButton
from PyQt6.QtCore import Qt

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _config_sandbox  # noqa: E402,F401  (isolates config.json; precedes app imports)
from ui_app import TrayFlyout, SafeComboBox
from device_manager import DeviceManager

app = QApplication.instance()
if app is None:
    app = QApplication(sys.argv)


def drain_device_worker(flyout, timeout: float = 5.0) -> None:
    """Wait for every queued device task, then deliver their results to the GUI thread."""
    flyout._device_executor.submit(lambda: None).result(timeout=timeout)
    app.processEvents()


class TestAllPagesQA(unittest.TestCase):
    """Rigorous QA verification across all 7 stacked pages of the Desktop Application."""

    def setUp(self):
        self.dev = DeviceManager()
        self.dev._connected = False
        self.dev._port = "COM3"
        self.dev._device_id = "B30"
        self.dev._firmware_id = "v1.2.0"
        self.patcher = patch.object(TrayFlyout, "_fetch_languages", return_value=None)
        self.patcher.start()
        self.flyout = TrayFlyout(self.dev, web_port=9121)

    def tearDown(self):
        self.flyout.dispose()
        app.processEvents()
        self.patcher.stop()

    def test_page_selector_items_and_count(self):
        """Page selector must have exactly 7 pages matching stack widget count."""
        expected_pages = [
            "Quick Actions",
            "Device Config",
            "Upload Images",
            "Status Screen",
            "QR Display",
            "Text Display",
            "Idle Mode",
        ]
        self.assertEqual(self.flyout.page_selector.count(), 7)
        for i, expected_title in enumerate(expected_pages):
            self.assertEqual(self.flyout.page_selector.itemText(i), expected_title)
        self.assertEqual(self.flyout.stack.count(), 7)

    def test_page_switching_geometry_and_visibility(self):
        """Switching between pages must update stack currentIndex properly."""
        for i in range(7):
            self.flyout.page_selector.setCurrentIndex(i)
            self.assertEqual(self.flyout.stack.currentIndex(), i)
            current_widget = self.flyout.stack.currentWidget()
            self.assertIsNotNone(current_widget)

    def test_page_0_quick_actions(self):
        """Page 0: Quick Actions must trigger corresponding device calls without errors."""
        self.flyout.page_selector.setCurrentIndex(0)
        self.dev._connected = True
        self.dev.send_command = MagicMock(return_value={"success": True})

        # Test each quick action invocation
        self.flyout._quick_send_idle()
        drain_device_worker(self.flyout)
        self.dev.send_command.assert_called_with("IDLE")

        self.flyout._quick_send_wake()
        drain_device_worker(self.flyout)
        self.dev.send_command.assert_called_with("WAKE")

        self.flyout._quick_send_restart()
        drain_device_worker(self.flyout)
        self.dev.send_command.assert_called_with("RESET")

        self.flyout._quick_send_wait()
        drain_device_worker(self.flyout)
        self.assertTrue(self.dev.send_command.call_args[0][0].startswith("WAIT**"))

        self.flyout._quick_send_pass()
        drain_device_worker(self.flyout)
        self.assertTrue(self.dev.send_command.call_args[0][0].startswith("PASS**"))
        self.assertTrue(self.flyout.btn_quick_pass.isEnabled())
        self.assertEqual(self.flyout.quick_feedback.text(), "Pass screen sent")

    def test_page_1_device_config(self):
        """Page 1: Device Config controls (Sliders, Timeouts, BLE, Buzzer, Logs)."""
        self.flyout.page_selector.setCurrentIndex(1)
        self.dev._connected = True
        self.dev.set_volume = MagicMock(return_value={"success": True})
        self.dev.set_brightness = MagicMock(return_value={"success": True})
        self.dev.set_timeout = MagicMock(return_value={"success": True})

        # Volume slider
        self.flyout.volume_slider.setValue(65)
        self.assertEqual(self.flyout.volume_val_label.text(), "65%")
        self.flyout._send_volume()
        drain_device_worker(self.flyout)
        self.dev.set_volume.assert_called_with(65)

        # Brightness slider
        self.flyout.brightness_slider.setValue(90)
        self.assertEqual(self.flyout.brightness_val_label.text(), "90%")
        self.flyout._send_brightness()
        drain_device_worker(self.flyout)
        self.dev.set_brightness.assert_called_with(90)

        # Timeouts
        self.flyout.timeout_qr.setText("180")
        self.flyout.timeout_pf.setText("15")
        self.flyout._send_timeout()
        drain_device_worker(self.flyout)
        self.dev.set_timeout.assert_called_with(180000, 15000)

        # Single BLE segmented toggle keeps Bluetooth card & PIN controls visible in both states
        self.dev.set_ble = MagicMock(return_value={"success": True})
        self.flyout.ble_segmented.setCurrentIndex(1, animate=False)
        drain_device_worker(self.flyout)
        self.dev.set_ble.assert_called_with(True)
        self.assertFalse(self.flyout.btn_ble_change_pin.isHidden())
        self.assertFalse(self.flyout.btn_ble_reset_pin.isHidden())
        self.flyout.ble_segmented.setCurrentIndex(0, animate=False)
        drain_device_worker(self.flyout)
        self.dev.set_ble.assert_called_with(False)
        self.assertFalse(self.flyout.btn_ble_change_pin.isHidden())
        self.assertFalse(self.flyout.btn_ble_reset_pin.isHidden())

    def test_page_2_upload_images(self):
        """Page 2: Upload Images controls and validation."""
        self.flyout.page_selector.setCurrentIndex(2)

        self.assertIsInstance(self.flyout.wallpaper_slot, SafeComboBox)
        self.assertEqual(self.flyout.wallpaper_slot.count(), 2)

        self.assertIsInstance(self.flyout.wallpaper_size, SafeComboBox)
        self.assertEqual(self.flyout.wallpaper_size.count(), 2)

        self.assertFalse(self.flyout.btn_upload_wallpaper.isEnabled())
        self.assertFalse(self.flyout.btn_upload_preview.isEnabled())

        # Selecting valid images renders thumbnail previews and enables upload buttons
        import tempfile
        from PIL import Image
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tf:
            img_path = tf.name
        try:
            Image.new("RGB", (64, 64), (239, 68, 68)).save(img_path, "JPEG")
            self.dev._connected = True
            with patch("PyQt6.QtWidgets.QFileDialog.getOpenFileName", return_value=(img_path, "")):
                self.flyout._select_wallpaper()
                self.flyout._select_preview_image()
            self.assertTrue(self.flyout.btn_upload_wallpaper.isEnabled())
            self.assertTrue(self.flyout.btn_upload_preview.isEnabled())
            self.assertIsNotNone(self.flyout.wallpaper_preview.pixmap())
            self.assertIsNotNone(self.flyout.preview_image_preview.pixmap())
        finally:
            Path(img_path).unlink(missing_ok=True)

    def test_page_3_status_screen(self):
        """Page 3: Status Screen preset changes update fields predictably."""
        self.flyout.page_selector.setCurrentIndex(3)

        # Changing dropdown updates fields
        self.flyout.status_type.setCurrentIndex(1)  # PASS
        self.assertEqual(self.flyout.status_field1.text(), "SUCCESS!")
        self.assertEqual(self.flyout.status_field2.text(), "Payment successful")

        self.flyout.status_type.setCurrentIndex(2)  # WAIT
        self.assertEqual(self.flyout.status_field1.text(), "Rs. 560.50")
        self.assertEqual(self.flyout.status_field2.text(), "Please wait...")

        self.flyout.status_type.setCurrentIndex(3)  # FAIL
        self.assertEqual(self.flyout.status_field1.text(), "Rs. 560.50")
        self.assertEqual(self.flyout.status_field2.text(), "Payment Failed")

        self.flyout.status_type.setCurrentIndex(0)  # INFO
        self.assertEqual(self.flyout.status_field1.text(), "Important")
        self.assertEqual(self.flyout.status_field2.text(), "Keep device connected")

    def test_page_4_qr_display(self):
        """Page 4: QR Display input fields and send dispatch."""
        self.flyout.page_selector.setCurrentIndex(4)
        self.dev._connected = True
        self.dev.send_command = MagicMock(return_value={"success": True})

        self.flyout.qr_amount.setText("Rs. 500.00")
        self.flyout.qr_scan_text.setText("SCAN & PAY")
        self.flyout.qr_payload.setPlainText("upi://pay?pa=merchant@bank&am=500")

        self.flyout._send_qr()
        drain_device_worker(self.flyout)
        self.dev.send_command.assert_called_with(
            "QR**Rs. 500.00**SCAN & PAY**upi://pay?pa=merchant@bank&am=500"
        )

    def test_page_5_text_display(self):
        """Page 5: Text Display input fields and send dispatch."""
        self.flyout.page_selector.setCurrentIndex(5)
        self.dev._connected = True
        self.dev.send_command = MagicMock(return_value={"success": True})

        self.flyout.text_title.setText("Special Notice")
        self.flyout.text_subtitle.setText("Banking Channel")
        self.flyout.text_msg.setPlainText("Service operational until 6 PM.")

        self.flyout._send_text()
        drain_device_worker(self.flyout)
        self.dev.send_command.assert_called_with(
            "TEXT**Special Notice**Banking Channel**Service operational until 6 PM."
        )

    def test_page_6_idle_mode_dynamic_controls(self):
        """Page 6: Idle Mode dropdown dynamic toggling of image/time inputs."""
        self.flyout.page_selector.setCurrentIndex(6)

        # SLEEP_WAKE: (index 0) - IMG1, sleep_sec, wake_sec visible; IMG2 and cycle times hidden
        self.flyout.idle_mode_dropdown.setCurrentIndex(0)
        self.assertFalse(self.flyout.idle_img1.isHidden())
        self.assertFalse(self.flyout.idle_sleep_sec.isHidden())
        self.assertFalse(self.flyout.idle_wake_sec.isHidden())
        self.assertTrue(self.flyout.idle_img2.isHidden())
        self.assertTrue(self.flyout.idle_time1_sec.isHidden())

        # SINGLE: (index 1) - Only IMG1 visible
        self.flyout.idle_mode_dropdown.setCurrentIndex(1)
        self.assertFalse(self.flyout.idle_img1.isHidden())
        self.assertTrue(self.flyout.idle_sleep_sec.isHidden())
        self.assertTrue(self.flyout.idle_img2.isHidden())

        # CYCLE: (index 2) - IMG1, IMG2, time1, time2 visible
        self.flyout.idle_mode_dropdown.setCurrentIndex(2)
        self.assertFalse(self.flyout.idle_img1.isHidden())
        self.assertFalse(self.flyout.idle_img2.isHidden())
        self.assertFalse(self.flyout.idle_time1_sec.isHidden())
        self.assertFalse(self.flyout.idle_time2_sec.isHidden())

        # SLEEP: (index 3) - IMG1 and sleep_sec visible, wake_sec and IMG2 hidden
        self.flyout.idle_mode_dropdown.setCurrentIndex(3)
        self.assertFalse(self.flyout.idle_img1.isHidden())
        self.assertFalse(self.flyout.idle_sleep_sec.isHidden())
        self.assertTrue(self.flyout.idle_wake_sec.isHidden())
        self.assertTrue(self.flyout.idle_img2.isHidden())

    def test_connection_state_visual_updates(self):
        """Device connected vs disconnected toggles commands area visibility and button icons."""
        # Disconnected state
        self.flyout._on_status_updated(False, "")
        self.assertTrue(self.flyout.commands_container.isHidden())
        self.assertEqual(self.flyout.btn_action.text(), "Connect")
        self.assertFalse(self.flyout.btn_action.icon().isNull())

        # Connected state
        self.flyout._on_status_updated(True, "COM3")
        self.assertFalse(self.flyout.commands_container.isHidden())
        self.assertEqual(self.flyout.btn_action.text(), "Disconnect")
        self.assertFalse(self.flyout.btn_action.icon().isNull())

    def test_upload_dimensions_match_screen_size_groups(self):
        """B30/B31 models emit 240x320 JPEGs and B32/B33 models emit 320x480 JPEGs."""
        import io
        import tempfile
        import threading
        from PIL import Image

        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tf:
            img_path = tf.name

        try:
            Image.new("RGB", (640, 480), (30, 120, 210)).save(img_path, "JPEG")
            self.dev._connected = True
            self.flyout.preview_file_path = img_path
            self.flyout.wallpaper_file_path = img_path

            # Verify 3.5" screen-size group (B32, B33) uploads exact 320x480 JPEGs
            for model_id in ("NIZIPOSB32", "NIZI_POS_B33"):
                self.dev._device_id = model_id
                self.flyout._on_status_updated(True, "COM14")
                self.assertEqual(self.flyout.preview_size.currentIndex(), 1)
                self.assertEqual(self.flyout.wallpaper_size.currentIndex(), 1)

                preview_done = threading.Event()
                wallpaper_done = threading.Event()
                captured = {}

                def _cap_preview(jpeg_bytes):
                    captured["preview"] = Image.open(io.BytesIO(jpeg_bytes)).size
                    preview_done.set()
                    return {"success": True}

                def _cap_wallpaper(jpeg_bytes, slot2=False, progress_callback=None):
                    captured["wallpaper"] = Image.open(io.BytesIO(jpeg_bytes)).size
                    wallpaper_done.set()
                    return {"success": True}

                self.dev.upload_image = _cap_preview
                self.dev.upload_wallpaper = _cap_wallpaper

                self.flyout._upload_preview_image()
                self.flyout._upload_wallpaper()
                self.assertTrue(preview_done.wait(timeout=3.0))
                self.assertTrue(wallpaper_done.wait(timeout=3.0))
                self.assertEqual(captured["preview"], (320, 480))
                self.assertEqual(captured["wallpaper"], (320, 480))

            # Verify 2.8" screen-size group (B30, B31) resolves 240x320
            for model_id in ("NIZIPOSB30", "NIZI_POS_B31"):
                self.dev._device_id = model_id
                self.flyout._apply_device_screen_profile()
                self.assertEqual(self.flyout.preview_size.currentIndex(), 0)
                self.assertEqual(self.flyout.wallpaper_size.currentIndex(), 0)
                self.assertEqual(self.flyout._resolve_upload_dimensions(self.flyout.preview_size), (240, 320))
                self.assertEqual(self.flyout._resolve_upload_dimensions(self.flyout.wallpaper_size), (240, 320))
        finally:
            Path(img_path).unlink(missing_ok=True)

    def test_update_urls_use_detected_model_without_hardcoded_fallback(self):
        """Language and firmware update links use detected model and omit model when unknown."""
        self.flyout.language_dropdown.clear()
        self.flyout.language_dropdown.addItems(["English"])
        self.dev._connected = False
        self.dev._port = "COM14"
        self.dev._device_id = "NIZI_POS_B33"
        self.dev._firmware_id = "2.1.0"
        self.dev._firmware_update_info = None

        with patch("ui_app.QDesktopServices.openUrl") as mock_open:
            self.flyout._open_language_update_page()
            lang_url = mock_open.call_args[0][0].toString()
            self.assertIn("model=B33", lang_url)
            self.assertIn("language=English", lang_url)

            self.flyout._open_firmware_update_page()
            fw_url = mock_open.call_args[0][0].toString()
            self.assertIn("model=B33", fw_url)
            self.assertIn("port=COM14", fw_url)

            # When device_id is None, never force a default model parameter
            self.dev._device_id = None
            self.flyout._open_language_update_page()
            unknown_url = mock_open.call_args[0][0].toString()
            self.assertNotIn("model=B31", unknown_url)

    def test_device_calls_run_off_gui_thread_and_lock_control_in_flight(self):
        """Serial calls execute on the worker; the triggering control is disabled until the result lands."""
        import threading

        self.dev._connected = True
        release = threading.Event()
        started = threading.Event()
        seen = {}

        def _slow_send(command):
            seen["thread"] = threading.current_thread()
            started.set()
            release.wait(timeout=5.0)
            return {"success": False, "error": "Device busy"}

        self.dev.send_command = _slow_send
        self.flyout._quick_send_idle()
        self.assertTrue(started.wait(timeout=5.0))
        self.assertIsNot(seen["thread"], threading.main_thread())
        self.assertFalse(self.flyout.btn_idle.isEnabled())

        release.set()
        drain_device_worker(self.flyout)
        self.assertTrue(self.flyout.btn_idle.isEnabled())
        self.assertEqual(self.flyout.quick_feedback.text(), "Device busy")

    def test_device_task_exception_is_reported_as_failure(self):
        """A device call that raises re-enables its control and surfaces the error text."""
        self.dev._connected = True
        self.dev.set_timeout = MagicMock(side_effect=OSError("port vanished"))
        self.flyout._send_timeout()
        drain_device_worker(self.flyout)
        self.assertTrue(self.flyout.btn_set_timeout.isEnabled())
        self.assertEqual(self.flyout.timeout_feedback.text(), "port vanished")

    def test_settings_query_applies_shared_parser_results(self):
        """Connected-state settings refresh parses device replies on the worker and updates controls."""
        replies = {
            "GET_VOLUME": "VOLUME**42",
            "GET_BRIGHTNESS": "BRIGHTNESS**77",
            "IS_BLE_ON": "TRUE",
            "GET_IDLE": "mode:CYCLE,img1:IMG2,time1:5000,img2:IMG1,time2:9000",
            "IS_BLE_PIN_CHANGED": "TRUE",
        }
        self.dev._connected = True
        self.dev.send_command = MagicMock(side_effect=lambda cmd: {"success": True, "response": replies[cmd]})
        self.flyout._query_device_settings()
        drain_device_worker(self.flyout)

        self.assertEqual(self.flyout.volume_slider.value(), 42)
        self.assertEqual(self.flyout.brightness_slider.value(), 77)
        self.assertTrue(self.flyout._ble_is_on)
        self.assertTrue(self.flyout._ble_pin_changed)
        self.assertEqual(self.flyout.idle_mode_dropdown.currentIndex(), 2)
        self.assertEqual(self.flyout.idle_time1_sec.text(), "5")
        self.assertEqual(self.flyout.idle_time2_sec.text(), "9")

    def test_dispose_stops_accepting_device_tasks(self):
        """After dispose no further device work is scheduled."""
        self.dev._connected = True
        self.dev.send_command = MagicMock(return_value={"success": True})
        self.flyout.dispose()
        self.assertIsNone(self.flyout._run_device_task(lambda: self.dev.send_command("IDLE")))
        self.dev.send_command.assert_not_called()


if __name__ == "__main__":
    unittest.main()

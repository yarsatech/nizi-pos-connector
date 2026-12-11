"""Tests for headless JSON-RPC backend bridge used by native macOS SwiftUI UI."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _config_sandbox  # noqa: E402,F401  (isolates config.json; precedes app imports)
from backend_rpc import _dispatch, _snapshot_state
from config import Config


class TestBackendRpc(unittest.TestCase):
    def setUp(self):
        self.mock_device = MagicMock()
        self.mock_device.connected = True
        self.mock_device.port = "/dev/cu.usbserial-10"
        self.mock_device.device_id = "NIZIPOS_B31"
        self.mock_device.firmware_id = "2.1.0"
        self.mock_device._auto_connect = True
        self.mock_device.firmware_update_info = None
        self.mock_device.send_command.return_value = {"success": True, "response": "OK"}

    def test_snapshot_state_structure(self):
        snap = _snapshot_state(self.mock_device)
        self.assertTrue(snap["connected"])
        self.assertEqual(snap["port"], "/dev/cu.usbserial-10")
        self.assertEqual(snap["device_id"], "NIZIPOS_B31")
        self.assertIn("api_key", snap)
        self.assertIn("cors_mode", snap)

    def test_send_command_validation_and_admin_guard(self):
        # Standard operational verb succeeds
        res = _dispatch(self.mock_device, "send_command", {"command": "IDLE", "allow_admin": False})
        self.assertTrue(res["success"])
        self.mock_device.send_command.assert_called_with("IDLE")

        # Admin verb blocked when allow_admin is False
        with self.assertRaises(ValueError):
            _dispatch(self.mock_device, "send_command", {"command": "FORMAT", "allow_admin": False})

        # Admin verb allowed when explicitly requested by local desktop UI
        res_admin = _dispatch(self.mock_device, "send_command", {"command": "RESET", "allow_admin": True})
        self.assertTrue(res_admin["success"])
        self.mock_device.send_command.assert_called_with("RESET")

    def test_query_device_settings_uses_shared_parser(self):
        dev = self.mock_device
        dev.get_volume.return_value = {"success": True, "response": "VOLUME**55"}
        dev.get_brightness.return_value = {"success": True, "response": "BRIGHTNESS**bad"}
        dev.is_ble_on.return_value = {"success": True, "response": "TRUE"}
        dev.get_idle.return_value = {"success": True, "response": "mode=SLEEP,inactivity_ms=45000"}
        dev.is_ble_pin_changed.return_value = {"success": False, "response": None, "error": "timeout"}

        out = _dispatch(dev, "query_device_settings", {})
        self.assertEqual(
            out,
            {"volume": 55, "ble": True, "idle": {"mode": "SLEEP", "inactivity_ms": "45000"}},
        )

    def test_upload_image_prepares_jpeg_with_shared_helper(self):
        with patch("backend_rpc.prepare_device_jpeg", return_value=b"\xff\xd8jpeg") as prep:
            dev = self.mock_device
            dev.upload_image.return_value = {"success": True}
            res = _dispatch(dev, "upload_image", {"path": "/tmp/x.png", "width": 320, "height": 480})
        self.assertTrue(res["success"])
        prep.assert_called_once_with("/tmp/x.png", 320, 480)
        dev.upload_image.assert_called_once_with(b"\xff\xd8jpeg")

    def test_auto_connect_and_cors_dispatch(self):
        res = _dispatch(self.mock_device, "set_auto_connect", {"enabled": False})
        self.assertFalse(res["auto_connect"])
        self.mock_device.enable_auto_connect.assert_called_with(False)

        with tempfile.TemporaryDirectory() as td:
            with patch("config.user_config_dir", return_value=td):
                temp_cfg = Config()
                with patch("backend_rpc.config", temp_cfg):
                    out = _dispatch(
                        self.mock_device,
                        "set_cors_settings",
                        {"mode": "allow_all", "origins": temp_cfg.default_cors_origins + ["http://test.localhost:8005/"]},
                    )
                    self.assertEqual(out["cors_mode"], "allow_all")
                    self.assertEqual(
                        out["cors_allowed_origins"], out["cors_default_origins"] + ["http://test.localhost:8005"]
                    )
                    self.assertIn("https://fonebiz.fonepay.com", out["cors_default_origins"])

                    # The frontend sends the full visible list; a default left out is removed.
                    out = _dispatch(
                        self.mock_device,
                        "set_cors_settings",
                        {"mode": "allowlist", "origins": ["http://test.localhost:8005"]},
                    )
                    self.assertEqual(out["cors_allowed_origins"], ["http://test.localhost:8005"])

    def test_check_ota_exposes_no_download_parameters(self):
        """The frontend learns only versions; URLs and digests stay inside the backend."""
        from ota.github import UpdateInfo

        service = MagicMock()
        service.check.return_value = UpdateInfo("9.9.9", "https://example.com/u.zip", "a" * 64)
        with patch("backend_rpc._ota_service", return_value=service):
            res = _dispatch(self.mock_device, "check_ota", {})
        self.assertTrue(res["update_available"])
        self.assertEqual(res["latest_version"], "9.9.9")
        self.assertNotIn("zip_url", res)
        self.assertNotIn("sha256", res)

    def test_install_ota_ignores_caller_supplied_urls(self):
        """install_ota installs only the update resolved by check_ota."""
        from ota.github import UpdateInfo

        pending = UpdateInfo("9.9.9", "https://github.com/o/r/u.zip", "a" * 64)
        service = MagicMock()
        service.pending = pending
        with patch("backend_rpc._ota_service", return_value=service):
            res = _dispatch(
                self.mock_device,
                "install_ota",
                {"zip_url": "https://attacker.example/evil.zip", "sha256": "b" * 64},
            )
        self.assertTrue(res["launched"])
        self.assertEqual(service.download.call_args[0][0], pending)
        service.install.assert_called_once_with(service.download.return_value)

    def test_install_ota_requires_prior_check(self):
        service = MagicMock()
        service.pending = None
        with patch("backend_rpc._ota_service", return_value=service):
            with self.assertRaises(RuntimeError):
                _dispatch(self.mock_device, "install_ota", {})
        service.download.assert_not_called()

if __name__ == "__main__":
    unittest.main()

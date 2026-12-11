"""
Failure-mode tests: the application degrades with a reported error instead of crashing or
failing silently (ISO 25010 reliability: fault tolerance, recoverability).
"""
import json
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _config_sandbox  # noqa: E402,F401  (isolates config.json; precedes app imports)
import device_manager
from config import Config


class TestServerBind(unittest.TestCase):
    def test_busy_port_raises_to_caller(self):
        """A busy port is reported to the caller instead of dying inside the server thread."""
        from web_server import port_in_use_message, start_server_thread

        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        port = blocker.getsockname()[1]
        try:
            with self.assertRaises(OSError) as ctx:
                start_server_thread(host="127.0.0.1", port=port)
            self.assertIn("another program", port_in_use_message(ctx.exception).lower())
        finally:
            blocker.close()


class TestConfigLoad(unittest.TestCase):
    def test_non_object_config_falls_back_to_defaults(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = Config.__new__(Config)
            cfg.config_dir = Path(td)
            cfg.config_file = Path(td) / "config.json"
            cfg.config_file.write_text(json.dumps(["not", "an", "object"]), encoding="utf-8")
            cfg._config = {}
            cfg.load()
            self.assertIsInstance(cfg._config, dict)
            self.assertEqual(cfg.cors_mode, "allowlist")

    @unittest.skipUnless(os.name == "posix", "POSIX permissions")
    def test_config_dir_is_owner_only(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = Config.__new__(Config)
            cfg.config_dir = Path(td) / "cfg"
            cfg.config_file = cfg.config_dir / "config.json"
            cfg._config = {}
            cfg.load()
            self.assertEqual(cfg.config_dir.stat().st_mode & 0o777, 0o700)


class TestSerialFaults(unittest.TestCase):
    def test_timeout_restore_survives_unplugged_port(self):
        ser = MagicMock()
        type(ser).timeout = property(lambda self: 1.0, MagicMock(side_effect=OSError("port vanished")))
        device_manager._restore_timeout(ser, 1.0)  # must not raise

    def test_frame_verb_hides_payload(self):
        self.assertEqual(device_manager._frame_verb("QR**Rs. 500**Merchant**000201..."), "QR")
        self.assertEqual(device_manager._frame_verb(""), "")

    def test_auto_connect_loop_survives_enumeration_error(self):
        dm = device_manager.DeviceManager()
        calls = {"n": 0}

        def flaky_detect():
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("driver error")
            raise SystemExit  # stop the loop after proving it continued

        dm.auto_detect = flaky_detect
        captured = {}

        class _Thread:
            def __init__(self, target, daemon=None, name=None):
                captured["target"] = target

            def start(self):
                pass

        with patch.object(device_manager.threading, "Thread", _Thread), \
                patch.object(device_manager.time, "sleep", lambda s: None):
            dm.start_auto_connect()
            with self.assertRaises(SystemExit):
                captured["target"]()
        self.assertEqual(calls["n"], 2)


class TestUpdaterRelaunch(unittest.TestCase):
    def test_failed_relaunch_is_reported(self):
        from ota import ota_updater

        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "NiziPOSConnector"
            exe.write_bytes(b"x")
            with patch.object(ota_updater, "_restart_app", side_effect=OSError("exec format")), \
                    patch.object(ota_updater, "_show_error_box") as box:
                ota_updater._launch_installed_app(td, str(exe))
            box.assert_called_once()


if __name__ == "__main__":
    unittest.main()

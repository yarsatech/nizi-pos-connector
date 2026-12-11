"""
Tests for web_server.py
"""
import os
import sys
import json
import unittest
from unittest.mock import patch

# Add project root to sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _config_sandbox  # noqa: E402,F401  (isolates config.json; precedes app imports)
from web_server import app, reset_rate_limits
from config import config, Config


class TestWebServerRoutes(unittest.TestCase):

    def setUp(self):
        app.config["TESTING"] = True
        reset_rate_limits()
        config.set_cors_settings("allowlist", ["https://nagarik.gibl.com.np"])
        # Use config's api key for authentication headers
        self.api_key = config.api_key
        self.headers = {"X-API-Key": self.api_key}
        self.client = app.test_client()

    def test_dashboard_loads_no_third_party_script(self):
        # The Socket.IO client is served from the app itself; the CSP admits no script host.
        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        page = res.get_data(as_text=True)
        self.assertNotRegex(page, r'<script[^>]+src="https?://')
        self.assertIn('src="/static/vendor/socket.io.min.js"', page)
        csp = res.headers["Content-Security-Policy"]
        script_src = next(d for d in csp.split(";") if d.strip().startswith("script-src"))
        self.assertNotIn("http", script_src)

        vendored = self.client.get("/static/vendor/socket.io.min.js")
        self.assertEqual(vendored.status_code, 200)
        self.assertIn(b"Socket.IO v4.7.5", vendored.data[:200])
        vendored.close()

    def test_firefox_extension_preflight_is_answered_without_key(self):
        # Firefox sends a CORS preflight from moz-extension:// even with host permission
        # granted; the extension's requests only proceed if it succeeds.
        origin = "moz-extension://6b3c0f6e-2f4a-4a8e-9a39-0e3c1f6d2a11"
        res = self.client.options("/api/command", headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type,x-api-key",
        })
        self.assertLess(res.status_code, 300)
        self.assertEqual(res.headers.get("Access-Control-Allow-Origin"), origin)
        allowed = res.headers.get("Access-Control-Allow-Headers", "").lower()
        self.assertIn("x-api-key", allowed)
        self.assertIn("content-type", allowed)
        self.assertIn("POST", res.headers.get("Access-Control-Allow-Methods", ""))

        res = self.client.get("/api/status", headers={"Origin": origin, **self.headers})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.headers.get("Access-Control-Allow-Origin"), origin)

    def test_api_auth_required(self):
        # Unauthenticated request should fail with 401
        res = self.client.get("/api/status")
        self.assertEqual(res.status_code, 401)

        # Authenticated request should succeed
        res = self.client.get("/api/status", headers=self.headers)
        self.assertEqual(res.status_code, 200)

    @patch("web_server.device")
    def test_api_get_volume(self, mock_device):
        mock_device.get_volume.return_value = {
            "success": True,
            "response": "VOLUME**45",
            "error": None,
        }
        res = self.client.get("/api/get-volume", headers=self.headers)
        self.assertEqual(res.status_code, 200)
        data = json.loads(res.data)
        self.assertTrue(data["success"])
        self.assertEqual(data["volume"], 45)

    @patch("web_server.device")
    def test_api_get_brightness(self, mock_device):
        mock_device.get_brightness.return_value = {
            "success": True,
            "response": "BRIGHTNESS**75",
            "error": None,
        }
        res = self.client.get("/api/get-brightness", headers=self.headers)
        self.assertEqual(res.status_code, 200)
        data = json.loads(res.data)
        self.assertTrue(data["success"])
        self.assertEqual(data["brightness"], 75)

    @patch("web_server.device")
    def test_api_get_ble(self, mock_device):
        mock_device.is_ble_on.return_value = {
            "success": True,
            "response": "TRUE",
            "error": None,
        }
        res = self.client.get("/api/get-ble", headers=self.headers)
        self.assertEqual(res.status_code, 200)
        data = json.loads(res.data)
        self.assertTrue(data["success"])
        self.assertTrue(data["ble_on"])

    @patch("web_server.device")
    def test_api_get_ble_false(self, mock_device):
        mock_device.is_ble_on.return_value = {
            "success": True,
            "response": "FALSE",
            "error": None,
        }
        res = self.client.get("/api/get-ble", headers=self.headers)
        self.assertEqual(res.status_code, 200)
        data = json.loads(res.data)
        self.assertTrue(data["success"])
        self.assertFalse(data["ble_on"])

    @patch("web_server.device")
    def test_api_get_idle(self, mock_device):
        mock_device.get_idle.return_value = {
            "success": True,
            "response": "MODE:SINGLE,image_name=IMG2",
            "error": None,
        }
        res = self.client.get("/api/get-idle", headers=self.headers)
        self.assertEqual(res.status_code, 200)
        data = json.loads(res.data)
        self.assertTrue(data["success"])
        self.assertEqual(data["idle_config"]["mode"], "SINGLE")
        self.assertEqual(data["idle_config"]["image_name"], "IMG2")

    @patch("web_server.device")
    def test_api_settings_get(self, mock_device):
        mock_device.get_volume.return_value = {"success": True, "response": "VOLUME**30", "error": None}
        mock_device.get_brightness.return_value = {"success": True, "response": "BRIGHTNESS**40", "error": None}
        mock_device.is_ble_on.return_value = {"success": True, "response": "FALSE", "error": None}
        mock_device.get_idle.return_value = {"success": True, "response": "MODE:CYCLE,img1=IMG1,time1=60000,img2=IMG2,time2=60000", "error": None}

        res = self.client.get("/api/settings", headers=self.headers)
        self.assertEqual(res.status_code, 200)
        data = json.loads(res.data)
        self.assertTrue(data["success"])
        settings = data["settings"]
        self.assertEqual(settings["volume"], 30)
        self.assertEqual(settings["brightness"], 40)
        self.assertFalse(settings["ble"])
        self.assertEqual(settings["idle_config"]["mode"], "CYCLE")
        self.assertEqual(settings["idle_config"]["img1"], "IMG1")

    @patch("web_server.get_languages")
    def test_api_languages(self, mock_get_languages):
        mock_get_languages.return_value = ["en", "np", "hi"]
        res = self.client.get("/api/languages", headers=self.headers)
        self.assertEqual(res.status_code, 200)
        data = json.loads(res.data)
        self.assertTrue(data["success"])
        self.assertEqual(data["languages"], ["en", "np", "hi"])

    @patch("web_server.device")
    @patch("web_server.build_update_url")
    def test_api_language_update_url(self, mock_build_update_url, mock_device):
        mock_device.device_id = "NIZIPOSB31"
        mock_device.port = "COM3"
        mock_build_update_url.return_value = "https://yarsa.tech/firmware-update?model=B31&port=COM3&language=np"

        # POST format
        res = self.client.post(
            "/api/language-update-url",
            json={"language": "np"},
            headers=self.headers,
        )
        self.assertEqual(res.status_code, 200)
        data = json.loads(res.data)
        self.assertTrue(data["success"])
        self.assertEqual(data["url"], "https://yarsa.tech/firmware-update?model=B31&port=COM3&language=np")

    @patch("web_server.device")
    def test_api_prepare_for_flash(self, mock_device):
        res = self.client.post(
            "/api/prepare-for-flash",
            json={"duration": 180},
            headers=self.headers,
        )
        self.assertEqual(res.status_code, 200)
        data = json.loads(res.data)
        self.assertTrue(data["success"])
        self.assertEqual(data["suspended_for"], 180)
        mock_device.suspend_auto_connect.assert_called_with(180)

    def test_client_config_auth_required(self):
        # Unauthenticated request to /client-config should fail with 401
        res = self.client.get("/client-config")
        self.assertEqual(res.status_code, 401)

        # Authenticated request succeeds and returns cors info
        res = self.client.get("/client-config", headers=self.headers)
        self.assertEqual(res.status_code, 200)
        data = json.loads(res.data)
        self.assertIn("cors_allowed_origins", data)
        self.assertIn("cors_mode", data)

    def test_cors_allowlist_enforcement(self):
        # Disallowed origin receives 403
        bad_headers = dict(self.headers)
        bad_headers["Origin"] = "https://malicious-website.com"
        res = self.client.get("/api/status", headers=bad_headers)
        self.assertEqual(res.status_code, 403)

        # Preflight OPTIONS from disallowed origin returns 403
        res = self.client.options("/api/status", headers={"Origin": "https://malicious-website.com"})
        self.assertEqual(res.status_code, 403)

        # Allowed origin receives 200 and Access-Control-Allow-Origin header
        good_origin = "https://nagarik.gibl.com.np"
        good_headers = dict(self.headers)
        good_headers["Origin"] = good_origin
        res = self.client.get("/api/status", headers=good_headers)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.headers.get("Access-Control-Allow-Origin"), good_origin)
        self.assertIsNone(res.headers.get("Access-Control-Allow-Credentials"))

        # Allowed origin with trailing slash should also be permitted
        slash_headers = dict(self.headers)
        slash_headers["Origin"] = "https://nagarik.gibl.com.np/"
        res = self.client.get("/api/status", headers=slash_headers)
        self.assertEqual(res.status_code, 200)

        # Browser extension origins should always be permitted (authenticated via API key)
        ext_headers = dict(self.headers)
        ext_headers["Origin"] = "chrome-extension://bbdeicbggjgcjehkpndmdfbepgebeeli"
        res = self.client.get("/api/status", headers=ext_headers)
        self.assertEqual(res.status_code, 200)

        # Chrome Private Network Access preflight on allowed origin returns PNA header
        res_pna = self.client.options(
            "/api/command",
            headers={
                "Origin": good_origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Private-Network": "true",
            },
        )
        self.assertEqual(res_pna.status_code, 200)
        self.assertEqual(res_pna.headers.get("Access-Control-Allow-Private-Network"), "true")

        # Disallowed origin must not receive PNA header
        res_pna_bad = self.client.options(
            "/api/command",
            headers={
                "Origin": "https://malicious-website.com",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Private-Network": "true",
            },
        )
        self.assertEqual(res_pna_bad.status_code, 403)
        self.assertIsNone(res_pna_bad.headers.get("Access-Control-Allow-Private-Network"))

    def test_cors_allow_all_mode(self):
        with patch.object(Config, "cors_mode", new_callable=lambda: "allow_all"):
            any_origin = "https://custom-merchant-erp.org"
            headers = dict(self.headers)
            headers["Origin"] = any_origin
            res = self.client.get("/api/status", headers=headers)
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.headers.get("Access-Control-Allow-Origin"), any_origin)

    @patch("web_server.device")
    def test_api_command_sanitization(self, mock_device):
        mock_device.send_command.return_value = {"success": True, "response": "OK", "error": None}

        # Valid command succeeds
        res = self.client.post(
            "/api/command",
            json={"command": "TEXT**Hello**World**Test"},
            headers=self.headers,
        )
        self.assertEqual(res.status_code, 200)

        # Command with newline injection fails with 400
        res = self.client.post(
            "/api/command",
            json={"command": "QR**10.00\nFORMAT**payload"},
            headers=self.headers,
        )
        self.assertEqual(res.status_code, 400)

        # Command with unapproved verb fails with 400 (NIZI-004)
        res = self.client.post(
            "/api/command",
            json={"command": "DROP_DATABASE**payload"},
            headers=self.headers,
        )
        self.assertEqual(res.status_code, 400)

        # Audit probe verb ZZZTEST fails with 400 (NIZI-004)
        res_probe = self.client.post(
            "/api/command",
            json={"command": "ZZZTEST"},
            headers=self.headers,
        )
        self.assertEqual(res_probe.status_code, 400)
        self.assertIn("not permitted", res_probe.get_json()["error"])

        # Administrative verbs are rejected from API with 400 (NIZI-004)
        for admin_verb in ["FORMAT", "RESET", "BLE_CHG_PIN**1234**5678"]:
            res_admin = self.client.post(
                "/api/command",
                json={"command": admin_verb},
                headers=self.headers,
            )
            self.assertEqual(res_admin.status_code, 400)
            self.assertIn("administrative", res_admin.get_json()["error"])

        # Unauthenticated request fails with 401 Unauthorized
        res_unauth = self.client.post(
            "/api/command",
            json={"command": "ZZZTEST"},
        )
        self.assertEqual(res_unauth.status_code, 401)

    def test_failed_auth_rate_limiting(self):
        reset_rate_limits()

        # 9 failed attempts return 401 Unauthorized
        for i in range(9):
            res = self.client.get("/api/status", headers={"X-API-Key": f"invalid_key_{i}"})
            self.assertEqual(res.status_code, 401)

        # 10th failed attempt triggers block threshold
        res = self.client.get("/api/status", headers={"X-API-Key": "invalid_key_10"})
        self.assertEqual(res.status_code, 401)

        # 11th attempt is throttled and returns 429 Too Many Requests
        res = self.client.get("/api/status", headers={"X-API-Key": "invalid_key_11"})
        self.assertEqual(res.status_code, 429)
        data = res.get_json()
        self.assertEqual(data.get("error"), "Too Many Requests")
        self.assertEqual(res.headers.get("Retry-After"), "60")

        # Even with valid key, blocked client is throttled until window expires
        res = self.client.get("/api/status", headers=self.headers)
        self.assertEqual(res.status_code, 429)

        # After reset, requests succeed normally
        reset_rate_limits()
        res = self.client.get("/api/status", headers=self.headers)
        self.assertEqual(res.status_code, 200)

    def test_rate_limit_is_partitioned_by_origin(self):
        """A hostile allowed origin locks out only itself, never the native POS caller."""
        reset_rate_limits()
        hostile = {"Origin": "https://nagarik.gibl.com.np"}
        for i in range(11):
            self.client.get("/api/status", headers={**hostile, "X-API-Key": f"bad_{i}"})
        res = self.client.get("/api/status", headers={**hostile, **self.headers})
        self.assertEqual(res.status_code, 429)

        # Origin-less native integration is unaffected.
        res = self.client.get("/api/status", headers=self.headers)
        self.assertEqual(res.status_code, 200)

    def test_non_loopback_host_is_rejected(self):
        """DNS rebinding: a page reaching 127.0.0.1 under its own hostname is refused."""
        res = self.client.get("/api/status", headers={**self.headers, "Host": "attacker.example:9121"})
        self.assertEqual(res.status_code, 421)
        for host in ("127.0.0.1:9121", "localhost:9121", "localhost"):
            with self.subTest(host=host):
                res = self.client.get("/api/status", headers={**self.headers, "Host": host})
                self.assertEqual(res.status_code, 200)

    def test_non_loopback_host_is_rejected_on_socketio_transport(self):
        """The Engine.IO handshake is answered outside Flask's before_request; the Host
        guard must still refuse a rebinding page before a transport session opens."""
        url = "/socket.io/?EIO=4&transport=polling"
        res = self.client.get(url, headers={"Host": "attacker.example:9121"})
        self.assertEqual(res.status_code, 421)
        self.assertNotIn(b"sid", res.data)
        res = self.client.get(url, headers={"Host": "127.0.0.1:9121"})
        self.assertEqual(res.status_code, 200)
        self.assertIn(b"sid", res.data)

    def test_socketio_does_not_offer_websocket_upgrade(self):
        """Waitress cannot serve WebSocket upgrades; the handshake must not advertise one,
        or every client connection triggers a failing upgrade (HTTP 500)."""
        res = self.client.get("/socket.io/?EIO=4&transport=polling", headers={"Host": "127.0.0.1:9121"})
        self.assertEqual(res.status_code, 200)
        handshake = json.loads(res.get_data(as_text=True)[1:])  # strip Engine.IO "open" packet type
        self.assertEqual(handshake["upgrades"], [])

    def test_dashboard_origin_is_allowed_in_allowlist_mode(self):
        """The dashboard served by this server may call its own API (POST carries Origin)."""
        res = self.client.get("/api/status", headers={**self.headers, "Origin": "http://127.0.0.1:9121"})
        self.assertEqual(res.status_code, 200)
        res = self.client.get("/api/status", headers={**self.headers, "Origin": "http://127.0.0.1:8080"})
        self.assertEqual(res.status_code, 403)

    def test_failed_auth_tracking_is_bounded(self):
        """Rotating Origin values cannot grow the throttle tables without limit."""
        import web_server
        reset_rate_limits()
        with patch.object(web_server, "MAX_TRACKED_CLIENTS", 16):
            for i in range(64):
                web_server._record_failed_auth(web_server._rate_limit_key("127.0.0.1", f"x-{i}" * 100))
            self.assertLessEqual(len(web_server._FAILED_AUTH_LOG), 16)
        key = web_server._rate_limit_key("127.0.0.1", "o" * 10_000)
        self.assertLessEqual(len(key), len("127.0.0.1|") + web_server.MAX_ORIGIN_KEY_CHARS)

    def test_key_rotation_revokes_socketio_sessions(self):
        """A Socket.IO session opened with the old key is dropped when the key changes."""
        from web_server import socketio
        client = socketio.test_client(app, auth={"token": self.api_key})
        self.assertTrue(client.is_connected())
        original = config._api_key_cache
        try:
            config._api_key_cache = "rotated-" + "k" * 40
            config._notify_api_key_changed()
            self.assertFalse(client.is_connected())
        finally:
            config._api_key_cache = original
            if client.is_connected():
                client.disconnect()

    @patch("web_server.device")
    def test_idle_mode_rejects_malformed_values(self, mock_device):
        cases = [
            {"mode": "SINGLE", "image_name": "IMG9"},
            {"mode": "CYCLE", "time1": "abc"},
            {"mode": "CYCLE", "time1": True},
            {"mode": "SLEEP", "inactivity_ms": 5},
            {"mode": "SLEEP_WAKE", "wake_ms": 10**12},
            {"mode": "BOGUS"},
        ]
        for body in cases:
            with self.subTest(body=body):
                res = self.client.post("/api/idle-mode", json=body, headers=self.headers)
                self.assertEqual(res.status_code, 400)
        mock_device.set_idle_single.assert_not_called()
        mock_device.set_idle_cycle.assert_not_called()

    @patch("web_server.device")
    def test_idle_mode_accepts_valid_cycle(self, mock_device):
        mock_device.set_idle_cycle.return_value = {"success": True, "response": "OK", "error": None}
        res = self.client.post(
            "/api/idle-mode",
            json={"mode": "CYCLE", "img1": "img2", "time1": "5000", "img2": "IMG1", "time2": 7000},
            headers=self.headers,
        )
        self.assertEqual(res.status_code, 200)
        mock_device.set_idle_cycle.assert_called_once_with("IMG2", 5000, "IMG1", 7000)

    @patch("web_server.device")
    def test_ble_requires_json_boolean(self, mock_device):
        res = self.client.post("/api/ble", json={"enabled": "false"}, headers=self.headers)
        self.assertEqual(res.status_code, 400)
        mock_device.set_ble.assert_not_called()

    def test_image_errors_do_not_echo_exception_text(self):
        import io
        res = self.client.post(
            "/api/upload-image",
            data={"image": (io.BytesIO(b"not-a-jpeg"), "x.jpg")},
            headers=self.headers,
            content_type="multipart/form-data",
        )
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.get_json()["error"], "Invalid image format or processing failed.")


if __name__ == "__main__":
    unittest.main()

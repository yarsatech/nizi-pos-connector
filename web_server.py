"""
Nizi POS Connector — Flask + Flask-SocketIO server (REST + realtime) for the UART display.
"""

import hashlib
import logging
import os
import threading
import time
from collections import OrderedDict, deque
from PIL import Image
Image.MAX_IMAGE_PIXELS = 2000 * 2000
from typing import Optional

from flask import Flask, jsonify, request, send_from_directory, Response
from flask_socketio import SocketIO, emit

from theme_support import get_web_theme_css, prefers_light_theme

from device_manager import (
    DeviceManager,
    compress_jpeg_for_device,
    resolve_screen_dimensions,
    validate_serial_frame,
)

import secrets

from config import config
from device_responses import parse_flag_response, parse_idle_config, parse_level_response
from security import constant_time_compare
from ota.firmware_api import get_languages, build_update_url, extract_model_code

logger = logging.getLogger(__name__)

# ── Globals ──────────────────────────────────────────────────────────────

app = Flask(__name__, static_folder="static", static_url_path="/static")
app.config["SECRET_KEY"] = config.api_key or secrets.token_hex(32)
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024  # 5MB limit

socketio = SocketIO(
    app,
    # Transport-level Origin enforcement mirrors the REST CORS policy.
    cors_allowed_origins=lambda origin, environ=None: is_origin_allowed(origin),
    async_mode="threading",
    # Waitress cannot hand a raw socket to a WebSocket upgrade, so every upgrade attempt
    # failed with HTTP 500 before the client fell back. Stay on HTTP long-polling.
    allow_upgrades=False,
)


class _LoopbackHostGuard:
    """Outermost WSGI layer: refuse non-loopback ``Host`` headers on every path.

    Flask-SocketIO answers ``/socket.io/`` in its own middleware, ahead of Flask's
    ``before_request``, so without this layer a DNS-rebinding page could still open an
    Engine.IO session. The namespace ``connect`` handler would refuse it, but the guard
    belongs at the transport boundary.
    """

    _BODY = b'{"success": false, "error": "Host not allowed"}'

    def __init__(self, wsgi_app):
        self.wsgi_app = wsgi_app

    def __call__(self, environ, start_response):
        host = environ.get("HTTP_HOST")
        if not is_host_allowed(host):
            logger.warning("Blocked request with non-loopback Host header: %.80s", host or "")
            start_response(
                "421 Misdirected Request",
                [("Content-Type", "application/json"), ("Content-Length", str(len(self._BODY)))],
            )
            return [self._BODY]
        return self.wsgi_app(environ, start_response)


app.wsgi_app = _LoopbackHostGuard(app.wsgi_app)

device = DeviceManager()

# ── Security & CORS Engine ───────────────────────────────────────────────

IDLE_IMAGE_SLOTS = ("IMG1", "IMG2")
IDLE_MAX_MS = 24 * 60 * 60 * 1000

PUBLIC_PATHS = frozenset({"/", "/favicon.ico", "/api/theme.css"})
PUBLIC_PREFIXES = ("/assets/", "/static/")


ALLOWED_EXTENSION_SCHEMES = (
    "chrome-extension://",
    "moz-extension://",
    "safari-extension://",
    "safari-web-extension://",
    "ms-browser-extension://",
)


_LOOPBACK_NAMES = frozenset({"127.0.0.1", "localhost", "[::1]"})


def _loopback_authorities() -> frozenset[str]:
    """``host:port`` forms under which this server is legitimately addressed."""
    port = config.server_port
    return frozenset({f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"})


def is_host_allowed(host: str | None) -> bool:
    """DNS-rebinding guard: only loopback authorities may address the server.

    A rebinding page reaches 127.0.0.1 under its own hostname, so its requests carry
    ``Host: attacker.example:9121`` and are refused before any handler runs.
    """
    if not host:
        return False
    host = host.strip().lower()
    return host in _loopback_authorities() or host in _LOOPBACK_NAMES


def is_origin_allowed(origin: str | None) -> bool:
    """
    Evaluate Origin against active CORS configuration.
    Non-browser (curl, desktop) requests have no Origin and are permitted.
    The dashboard served by this server (its own loopback origin) is permitted.
    All browser extensions (Chrome, Firefox, Safari, Edge) are permitted and authenticated via API key.
    In 'allow_all' mode, all origins are permitted.
    In 'allowlist' mode, origin must match configured allowed list (case-insensitive).
    """
    if not origin:
        return True
    clean_origin = origin.rstrip("/").lower()
    if clean_origin.startswith(ALLOWED_EXTENSION_SCHEMES):
        return True
    if clean_origin.startswith("http://") and clean_origin[len("http://"):] in _loopback_authorities():
        return True
    if config.cors_mode == "allow_all":
        return True
    allowed = [o.rstrip("/").lower() for o in config.cors_allowed_origins]
    return clean_origin in allowed



# ── In-Memory Auth Rate Limiting / Brute-Force Throttle ───────────────────
_AUTH_LOCK = threading.Lock()
# Bounded (LRU) so a caller rotating Origin values cannot grow server memory without limit.
_FAILED_AUTH_LOG: "OrderedDict[str, deque[float]]" = OrderedDict()
_BLOCKED_CLIENTS: "OrderedDict[str, float]" = OrderedDict()
MAX_TRACKED_CLIENTS = 1024
MAX_ORIGIN_KEY_CHARS = 128

MAX_FAILED_AUTH_ATTEMPTS = 10
AUTH_WINDOW_SECONDS = 60.0
AUTH_BLOCK_DURATION_SECONDS = 60.0


def _rate_limit_key(client_ip: Optional[str], origin: Optional[str]) -> str:
    """Partition throttling by caller origin.

    Every local caller shares 127.0.0.1, so an IP-only bucket would let one browser
    extension or page lock out the POS integration. Browsers cannot forge ``Origin``,
    so each web origin (and the origin-less native bucket) is throttled independently.
    """
    clean_origin = (origin or "-").rstrip("/").lower()[:MAX_ORIGIN_KEY_CHARS]
    return f"{client_ip or '127.0.0.1'}|{clean_origin}"


def _is_client_rate_limited(client_ip: str) -> bool:
    """Check if the client IP is currently blocked due to excessive failed auth attempts."""
    now = time.time()
    with _AUTH_LOCK:
        block_until = _BLOCKED_CLIENTS.get(client_ip, 0.0)
        if now < block_until:
            return True
        if client_ip in _BLOCKED_CLIENTS:
            del _BLOCKED_CLIENTS[client_ip]
        return False


def _record_failed_auth(client_ip: str) -> bool:
    """Record a failed auth attempt. Blocks client if threshold (10 / min) is exceeded."""
    now = time.time()
    with _AUTH_LOCK:
        attempts = _FAILED_AUTH_LOG.setdefault(client_ip, deque())
        _FAILED_AUTH_LOG.move_to_end(client_ip)
        while len(_FAILED_AUTH_LOG) > MAX_TRACKED_CLIENTS:
            _FAILED_AUTH_LOG.popitem(last=False)
        cutoff = now - AUTH_WINDOW_SECONDS
        while attempts and attempts[0] < cutoff:
            attempts.popleft()
        attempts.append(now)

        if len(attempts) >= MAX_FAILED_AUTH_ATTEMPTS:
            _BLOCKED_CLIENTS[client_ip] = now + AUTH_BLOCK_DURATION_SECONDS
            _BLOCKED_CLIENTS.move_to_end(client_ip)
            while len(_BLOCKED_CLIENTS) > MAX_TRACKED_CLIENTS:
                _BLOCKED_CLIENTS.popitem(last=False)
            attempts.clear()
            logger.warning(
                "Excessive failed auth attempts from %s (%d in %.0fs). Client blocked for %.0fs.",
                client_ip,
                MAX_FAILED_AUTH_ATTEMPTS,
                AUTH_WINDOW_SECONDS,
                AUTH_BLOCK_DURATION_SECONDS,
            )
            return True
        return False


def _clear_failed_auth(client_ip: str) -> None:
    """Clear recorded failure timestamps upon successful authentication."""
    with _AUTH_LOCK:
        _FAILED_AUTH_LOG.pop(client_ip, None)


def reset_rate_limits() -> None:
    """Reset all in-memory rate limiting state (useful for tests and manual resets)."""
    with _AUTH_LOCK:
        _FAILED_AUTH_LOG.clear()
        _BLOCKED_CLIENTS.clear()


@app.before_request
def enforce_security_and_cors():
    """
    1. Reject requests from unauthorized Origins (CORS lockdown).
    2. Enforce default-deny authentication on all non-public endpoints.
    """
    if not is_host_allowed(request.host):
        logger.warning("Blocked request with non-loopback Host header: %.80s", request.host)
        return jsonify({"success": False, "error": "Host not allowed"}), 421

    origin = request.headers.get("Origin")
    if origin and not is_origin_allowed(origin):
        logger.warning(
            "Blocked request from unauthorized Origin: %s (mode: %s)",
            origin,
            config.cors_mode,
        )
        if request.method == "OPTIONS":
            return "", 403
        return jsonify({"success": False, "error": "Origin not allowed by policy"}), 403

    if request.method == "OPTIONS":
        return None

    # Public static and asset paths
    if request.path in PUBLIC_PATHS or any(request.path.startswith(p) for p in PUBLIC_PREFIXES):
        return None

    client_ip = request.remote_addr or "127.0.0.1"
    rate_key = _rate_limit_key(client_ip, origin)

    # Brute-force throttling / rate-limiting
    if _is_client_rate_limited(rate_key):
        logger.warning("Throttled request to %s from rate-limited client %s", request.path, client_ip)
        resp = jsonify({
            "success": False,
            "error": "Too Many Requests",
            "message": "Too many failed authentication attempts. Please wait before retrying."
        })
        resp.headers["Retry-After"] = str(int(AUTH_BLOCK_DURATION_SECONDS))
        return resp, 429

    # Enforce API key authentication (default-deny)
    expected_key = config.api_key
    if not expected_key:
        logger.error("API Key unreadable or uninitialized; failing closed")
        return jsonify({"success": False, "error": "Server credential unavailable"}), 503

    provided_key = request.headers.get("X-API-Key")
    if not constant_time_compare(provided_key, expected_key):
        if provided_key:
            _record_failed_auth(rate_key)
        origin_hint = f" (Origin: {origin})" if origin else ""
        logger.warning("Unauthorized request to %s from %s%s", request.path, client_ip, origin_hint)
        return jsonify({"success": False, "error": "Unauthorized"}), 401

    _clear_failed_auth(rate_key)
    return None


@app.after_request
def add_cors_headers(response):
    """Reflect allowed Origin and inject standard banking-grade security headers."""
    origin = request.headers.get("Origin")
    if origin and is_origin_allowed(origin):
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Headers"] = "X-API-Key, Content-Type"
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS, PUT, DELETE"
        response.headers["Vary"] = "Origin"
        if request.headers.get("Access-Control-Request-Private-Network") == "true":
            response.headers["Access-Control-Allow-Private-Network"] = "true"

    # Banking-grade defensive HTTP headers (ISO 27001 A.14.1.2, OWASP A05:2021)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; "
        "img-src 'self' data:; "
        "connect-src 'self' ws: wss:;"
    )
    if request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"

    return response


# ── Socket.IO session registry ───────────────────────────────────────────
# Each connection is authorised once at connect; the key it used is remembered (as a digest)
# so a key rotation revokes connections opened with the old key.
_WS_LOCK = threading.Lock()
_WS_CLIENT_KEY_DIGESTS: dict[str, str] = {}


def _key_digest(key: Optional[str]) -> str:
    return hashlib.sha256((key or "").encode("utf-8")).hexdigest()


def _ws_client_is_current(sid: str) -> bool:
    with _WS_LOCK:
        digest = _WS_CLIENT_KEY_DIGESTS.get(sid)
    return digest is not None and constant_time_compare(digest, _key_digest(config.api_key))


def revoke_stale_socket_clients() -> int:
    """Disconnect every Socket.IO client authorised with a key that is no longer current."""
    current = _key_digest(config.api_key)
    with _WS_LOCK:
        stale = [sid for sid, d in _WS_CLIENT_KEY_DIGESTS.items() if not constant_time_compare(d, current)]
        for sid in stale:
            del _WS_CLIENT_KEY_DIGESTS[sid]
    for sid in stale:
        try:
            socketio.server.disconnect(sid, namespace="/")
        except Exception:
            logger.debug("Socket.IO disconnect of revoked client %s failed", sid, exc_info=True)
    if stale:
        logger.info("Revoked %d Socket.IO session(s) after API key change", len(stale))
    return len(stale)


config.add_api_key_listener(revoke_stale_socket_clients)


def _on_device_status(connected: bool, port: Optional[str]):
    """Push connection status to every currently authorised browser client."""
    payload = {
        "connected": connected,
        "port": port,
        "device_id": device.device_id,
        "firmware_id": device.firmware_id,
        "update_available": (device.firmware_update_info or {}).get("update_available", False),
    }
    current = _key_digest(config.api_key)
    with _WS_LOCK:
        sids = [sid for sid, d in _WS_CLIENT_KEY_DIGESTS.items() if constant_time_compare(d, current)]
    for sid in sids:
        try:
            socketio.emit("device_status", payload, to=sid)
        except Exception:
            logger.debug("device_status emit to %s failed", sid, exc_info=True)


device.set_status_callback(_on_device_status)

# ── Static / UI ──────────────────────────────────────────────────────────


@app.route("/")
def index():
    return send_from_directory("static", "index.html")


@app.route("/favicon.ico")
def favicon():
    return send_from_directory("assets", "icon.ico")

# Serve packaged assets (PyInstaller bundles repo-root `assets/`).
@app.route("/assets/<path:filename>")
def assets_file(filename: str):
    return send_from_directory("assets", filename)

@app.route("/client-config")
def client_config():
    return jsonify(
        {
            "contact_url": config.contact_url,
            "whatsapp_url": config.whatsapp_url,
            "cors_allowed_origins": config.cors_allowed_origins,
            "cors_mode": config.cors_mode,
        }
    )


# ── REST API ─────────────────────────────────────────────────────────────

_THEME_CACHE_TTL_S = 5.0
_theme_cache: dict = {"at": None, "is_light": True}
_theme_cache_lock = threading.Lock()


def _cached_prefers_light_theme() -> bool:
    """OS theme probe (may spawn a subprocess) cached briefly: the route is unauthenticated."""
    now = time.monotonic()
    with _theme_cache_lock:
        if _theme_cache["at"] is None or now - _theme_cache["at"] > _THEME_CACHE_TTL_S:
            _theme_cache["is_light"] = prefers_light_theme()
            _theme_cache["at"] = now
        return _theme_cache["is_light"]


@app.route("/api/theme.css")
def api_theme_css():
    """Serve CSS variables for the current OS appearance."""
    css_content = get_web_theme_css(_cached_prefers_light_theme())
    return Response(css_content, mimetype="text/css")


@app.route("/api/status")
def api_status():
    return jsonify({
        "connected": device.connected,
        "port": device.port,
        "device_id": device.device_id,
        "firmware_id": device.firmware_id,
    })


@app.route("/api/connect", methods=["POST"])
def api_connect():
    data = request.get_json(silent=True) or {}
    port = data.get("port")  # None means auto-detect
    result = device.connect(port)
    return jsonify(result)


@app.route("/api/disconnect", methods=["POST"])
def api_disconnect():
    result = device.disconnect()
    return jsonify(result)


@app.route("/api/command", methods=["POST"])
def api_command():
    data = request.get_json(silent=True) or {}
    command = data.get("command")
    if not isinstance(command, str) or not command.strip():
        return jsonify({"success": False, "error": "Invalid or missing command."}), 400

    try:
        clean_cmd = validate_serial_frame(command, allow_admin=False)
    except ValueError as err:
        logger.warning("Rejected invalid command: %s", err)
        return jsonify({"success": False, "error": str(err)}), 400

    result = device.send_command(clean_cmd)
    return jsonify(result)


@app.route("/api/firmware")
def api_firmware():
    """Return the device firmware version, update availability, and update URL."""
    firmware_id = device.firmware_id
    device_id = device.device_id
    connected = device.connected
    update_info = device.firmware_update_info or {}

    return jsonify({
        "connected": connected,
        "device_id": device_id,
        "firmware_id": firmware_id,
        "update_available": update_info.get("update_available", False),
        "latest_version": update_info.get("latest_clean"),
        "update_url": update_info.get("update_url"),
    })


def _extract_and_compress_upload(label: str = "Image") -> tuple[Optional[bytes], Optional[tuple]]:
    """Validate uploaded multipart JPEG file and compress it for the requested screen size."""
    if "image" not in request.files:
        return None, (jsonify({"success": False, "error": "No image file provided."}), 400)
    file = request.files["image"]

    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in (".jpg", ".jpeg"):
        return None, (jsonify({"success": False, "error": "Only JPG/JPEG files are allowed."}), 400)

    raw_data = file.read()
    if not raw_data:
        return None, (jsonify({"success": False, "error": "Empty image file."}), 400)

    size_str = request.form.get("size", "320x480")
    width, height = resolve_screen_dimensions(size_str, fallback_index=1, cap_bounds=(10, 800))

    try:
        jpeg_data = compress_jpeg_for_device(
            raw_data,
            width,
            height,
            require_jpeg=True,
            max_input_dim=2000,
        )
        logger.info(f"{label} processed: {len(jpeg_data)} bytes ({width}x{height})")
        return jpeg_data, None
    except ValueError as e:
        msg = str(e)
        logger.warning(f"{label} validation error: {msg}")
        return None, (jsonify({"success": False, "error": msg}), 400)
    except Exception as e:
        logger.error(f"{label} processing error: {e}")
        return None, (jsonify({"success": False, "error": "Invalid image format or processing failed."}), 400)


@app.route("/api/upload-image", methods=["POST"])
def api_upload_image():
    jpeg_data, err_resp = _extract_and_compress_upload("Image")
    if err_resp:
        return err_resp
    result = device.upload_image(jpeg_data)
    return jsonify(result)


@app.route("/api/settings", methods=["GET", "POST"])
def api_settings():
    if request.method == "GET":
        settings = {}
        volume = parse_level_response(device.get_volume())
        if volume is not None:
            settings["volume"] = volume
        brightness = parse_level_response(device.get_brightness())
        if brightness is not None:
            settings["brightness"] = brightness
        ble = parse_flag_response(device.is_ble_on())
        if ble is not None:
            settings["ble"] = ble
        res_idle = device.get_idle()
        if res_idle.get("success") and res_idle.get("response"):
            settings["idle_config"] = parse_idle_config(res_idle["response"])

        return jsonify({"success": True, "settings": settings})

    data = request.get_json(silent=True) or {}
    results = {}

    try:
        if "volume" in data:
            val = int(data["volume"])
            if 0 <= val <= 100:
                results["volume"] = device.set_volume(val)
        if "brightness" in data:
            val = int(data["brightness"])
            if 0 <= val <= 100:
                results["brightness"] = device.set_brightness(val)
        if "screentime" in data:
            val = int(data["screentime"])
            if 1 <= val <= 3600:
                results["screentime"] = device.set_screentime(val)
    except (ValueError, TypeError):
        return jsonify({"success": False, "error": "Invalid settings value type."}), 400

    if not results:
        return jsonify({"success": False, "error": "No valid settings provided."}), 400
    return jsonify({"success": True, "results": results})


@app.route("/api/timeout", methods=["POST"])
def api_timeout():
    """Set screen timeouts for QR and Pass/Fail displays (in seconds)."""
    data = request.get_json(silent=True) or {}
    try:
        qr_sec = int(data.get("qr_timeout", 300))
        pf_sec = int(data.get("pf_timeout", 20))
        if not (1 <= qr_sec <= 3600) or not (1 <= pf_sec <= 3600):
            return jsonify({"success": False, "error": "Timeout values must be between 1 and 3600."}), 400
    except (ValueError, TypeError):
        return jsonify({"success": False, "error": "Invalid timeout value type."}), 400
    result = device.set_timeout(qr_sec * 1000, pf_sec * 1000)
    return jsonify(result)


@app.route("/api/buzzer", methods=["POST"])
def api_buzzer():
    """Enable or disable the buzzer (B30 has it disabled by default)."""
    data = request.get_json(silent=True) or {}
    try:
        enabled = int(data.get("enabled", 1))
        if enabled not in (0, 1):
            return jsonify({"success": False, "error": "Buzzer value must be 0 or 1."}), 400
    except (ValueError, TypeError):
        return jsonify({"success": False, "error": "Invalid buzzer value."}), 400
    result = device.activate_buzzer(enabled)
    return jsonify(result)


@app.route("/api/idle-mode", methods=["POST"])
def api_idle_mode():
    """
    Set the device idle mode.
    Modes: SINGLE, CYCLE, SLEEP, SLEEP_WAKE
    """
    data = request.get_json(silent=True) or {}
    mode = str(data.get("mode") or "").upper().strip()

    def image(key: str, default: str) -> str:
        value = str(data.get(key, default)).strip().upper()
        if value not in IDLE_IMAGE_SLOTS:
            raise ValueError(f"'{key}' must be one of {', '.join(IDLE_IMAGE_SLOTS)}")
        return value

    def millis(key: str, default: int, minimum: int = 0) -> int:
        raw = data.get(key, default)
        if isinstance(raw, bool):
            raise ValueError(f"'{key}' must be an integer number of milliseconds")
        try:
            value = int(raw)
        except (TypeError, ValueError):
            raise ValueError(f"'{key}' must be an integer number of milliseconds") from None
        if not minimum <= value <= IDLE_MAX_MS:
            raise ValueError(f"'{key}' must be between {minimum} and {IDLE_MAX_MS}")
        return value

    try:
        if mode == "SINGLE":
            result = device.set_idle_single(image("image_name", "IMG1"))
        elif mode == "CYCLE":
            result = device.set_idle_cycle(
                image("img1", "IMG1"), millis("time1", 60000, 1000),
                image("img2", "IMG2"), millis("time2", 60000, 1000),
            )
        elif mode == "SLEEP":
            result = device.set_idle_sleep(image("image_name", "IMG1"), millis("inactivity_ms", 30000, 30000))
        elif mode == "SLEEP_WAKE":
            result = device.set_idle_sleep_wake(
                image("image_name", "IMG1"), millis("sleep_ms", 30000, 30000), millis("wake_ms", 120000, 1000)
            )
        else:
            return jsonify({"success": False, "error": f"Unknown idle mode: {mode!r}. Use SINGLE, CYCLE, SLEEP, or SLEEP_WAKE."}), 400
    except ValueError as err:
        return jsonify({"success": False, "error": str(err)}), 400

    return jsonify(result)


@app.route("/api/upload-idle-image", methods=["POST"])
def api_upload_idle_image():
    """Upload a persistent idle image (IMG1 or IMG2) to the device."""
    slot = request.form.get("slot", "1").strip()
    if slot not in ("1", "2"):
        return jsonify({"success": False, "error": "Slot must be '1' or '2'."}), 400

    jpeg_data, err_resp = _extract_and_compress_upload(f"Idle image (slot {slot})")
    if err_resp:
        return err_resp

    result = device.upload_wallpaper(jpeg_data, slot2=(slot == "2"))
    return jsonify(result)


@app.route("/api/get-volume", methods=["GET", "POST"])
def api_get_volume():
    """Query speaker volume level from the device."""
    result = device.get_volume()
    if result.get("success") and result.get("response"):
        resp = result["response"]
        if "**" in resp:
            try:
                result["volume"] = int(resp.split("**")[1])
            except ValueError:
                pass
    return jsonify(result)


@app.route("/api/get-brightness", methods=["GET", "POST"])
def api_get_brightness():
    """Query LCD backlight brightness level from the device."""
    result = device.get_brightness()
    if result.get("success") and result.get("response"):
        resp = result["response"]
        if "**" in resp:
            try:
                result["brightness"] = int(resp.split("**")[1])
            except ValueError:
                pass
    return jsonify(result)


@app.route("/api/get-ble", methods=["GET", "POST"])
def api_get_ble():
    """Query whether BLE stack is currently running."""
    result = device.is_ble_on()
    if result.get("success") and result.get("response"):
        result["ble_on"] = (result["response"] == "TRUE")
    return jsonify(result)


@app.route("/api/get-idle", methods=["GET", "POST"])
def api_get_idle():
    """Query the current idle configuration from the device."""
    result = device.get_idle()
    if result.get("success") and result.get("response"):
        result["idle_config"] = parse_idle_config(result["response"])
    return jsonify(result)


@app.route("/api/languages", methods=["GET"])
def api_languages():
    """Get list of supported languages from Yarsa API."""
    langs = get_languages()
    return jsonify({"success": True, "languages": langs})


@app.route("/api/language-update-url", methods=["GET", "POST"])
def api_language_update_url():
    """Build update URL for specific language and model."""
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
    else:
        data = request.args
        
    lang = data.get("language")
    if not lang:
        return jsonify({"success": False, "error": "Missing 'language' parameter."}), 400
        
    model = getattr(device, "model", None) or extract_model_code(device.device_id)
    if not model:
        return jsonify({"success": False, "error": "Device model could not be determined. Please ensure device is connected."}), 400
        
    url = build_update_url(model=model, port=device.port, language=lang)
    return jsonify({"success": True, "url": url})


@app.route("/api/prepare-for-flash", methods=["POST"])
def api_prepare_for_flash():
    """Suspend auto-connection and disconnect serial port to free it for flashing."""
    data = request.get_json(silent=True) or {}
    try:
        duration = int(data.get("duration", 120))
    except (ValueError, TypeError):
        duration = 120
    duration = max(10, min(duration, 600))

    device.suspend_auto_connect(duration)
    device.disconnect()
    return jsonify({"success": True, "suspended_for": duration})


@app.route("/api/ble", methods=["POST"])
def api_ble():
    """Enable or disable Bluetooth (BLE_ON / BLE_OFF)."""
    data = request.get_json(silent=True) or {}
    enabled = data.get("enabled")
    if not isinstance(enabled, bool):
        return jsonify({"success": False, "error": "'enabled' must be a JSON boolean (true/false)."}), 400
    result = device.set_ble(enabled)
    return jsonify(result)


# ── SocketIO events ──────────────────────────────────────────────────────


@socketio.on("connect")
def ws_connect(auth=None):
    """Verify origin and API token on SocketIO connection."""
    origin = request.headers.get("Origin")
    if origin and not is_origin_allowed(origin):
        logger.warning("Rejected SocketIO connection from disallowed Origin: %s", origin)
        return False
    if not is_host_allowed(request.host):
        logger.warning("Rejected SocketIO connection with non-loopback Host header")
        return False

    client_ip = request.remote_addr or "127.0.0.1"
    rate_key = _rate_limit_key(client_ip, origin)
    if _is_client_rate_limited(rate_key):
        logger.warning("Rejected SocketIO connection due to rate limiting from %s", client_ip)
        return False

    token = auth.get("token") if isinstance(auth, dict) else None
    if not constant_time_compare(token, config.api_key):
        _record_failed_auth(rate_key)
        logger.warning("Unauthorized SocketIO connection attempt from %s", client_ip)
        return False

    _clear_failed_auth(rate_key)
    with _WS_LOCK:
        _WS_CLIENT_KEY_DIGESTS[request.sid] = _key_digest(token)

    # Initial state goes to the connecting client only.
    emit(
        "device_status",
        {
            "connected": device.connected,
            "port": device.port,
            "device_id": device.device_id,
            "firmware_id": device.firmware_id,
            "update_available": (device.firmware_update_info or {}).get("update_available", False),
        },
    )


@socketio.on("disconnect")
def ws_disconnect(*_args):
    with _WS_LOCK:
        _WS_CLIENT_KEY_DIGESTS.pop(request.sid, None)


@socketio.on("send_command")
def ws_send_command(data):
    if not _ws_client_is_current(request.sid):
        # Authorised with a key that has since been rotated: refuse and drop the session.
        revoke_stale_socket_clients()
        return
    command = data.get("command", "") if isinstance(data, dict) else ""
    try:
        clean_cmd = validate_serial_frame(command, allow_admin=False)
    except ValueError as err:
        emit("command_result", {"command": command, "success": False, "error": str(err)})
        return
    result = device.send_command(clean_cmd)
    emit("command_result", {"command": clean_cmd, **result})


# ── Server lifecycle ────────────────────────────────────────────────────


def _serve_forever(server) -> None:
    try:
        server.run()
    except Exception:
        logger.critical("Web server stopped unexpectedly", exc_info=True)


def start_server_thread(host=None, port=None) -> threading.Thread:
    """Bind the listening socket on the caller's thread, then serve from a daemon thread.

    Binding first means a busy port (another instance, or another program on 9121) raises
    ``OSError`` to the caller, which reports it, instead of dying silently in the thread.
    """
    import waitress

    h = host or config.server_host
    p = port or config.server_port
    server = waitress.create_server(app, host=h, port=p, threads=16, ident=None)
    logger.info("Serving via Waitress on %s:%s", h, p)
    t = threading.Thread(target=_serve_forever, args=(server,), daemon=True, name="waitress")
    t.start()
    return t


def port_in_use_message(err: BaseException) -> str:
    """Operator-facing text for a server bind failure."""
    return (
        f"The local service could not start on {config.server_host}:{config.server_port}. "
        "Another copy of Nizi POS Connector or another program is using this port. "
        f"Close it and start the app again. ({err})"
    )


def get_device_manager() -> DeviceManager:
    """Return the singleton DeviceManager instance."""
    return device

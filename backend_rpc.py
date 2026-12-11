"""
Headless JSON-RPC bridge over stdin/stdout for native desktop frontends (macOS SwiftUI).

Runs Waitress WSGI + DeviceManager auto-connect without spawning PyQt6 UI, and
exposes local-only pipe RPC for desktop controls (including administrative
serial verbs that remain blocked on the HTTP/WebSocket API).
"""

from __future__ import annotations

import json
import logging
import sys
import threading
from typing import Any

from config import APP_NAME, APP_VERSION, config
from device_manager import validate_serial_frame
from device_responses import collect_device_settings, prepare_device_jpeg
from ota.firmware_api import build_update_url, extract_model_code, get_languages
from ota.service import OtaService
from web_server import get_device_manager, start_server_thread

logger = logging.getLogger("nizi_pos_connector.backend_rpc")
_STDOUT_LOCK = threading.Lock()
_OTA_LOCK = threading.Lock()
_OTA_SERVICE: OtaService | None = None


def _ota_service() -> OtaService:
    """Process-wide OTA pipeline; ``install_ota`` only installs what ``check_ota`` resolved."""
    global _OTA_SERVICE
    with _OTA_LOCK:
        if _OTA_SERVICE is None:
            _OTA_SERVICE = OtaService(
                github_repo=config.github_repo,
                current_version=APP_VERSION,
                config_dir=config.config_dir,
            )
        return _OTA_SERVICE


def _emit(payload: dict[str, Any]) -> None:
    line = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    with _STDOUT_LOCK:
        try:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()
        except (BrokenPipeError, OSError, ValueError):
            # Frontend has gone away; stdin EOF follows and ends the process.
            logger.warning("Frontend pipe closed; dropping %s", payload.get("event") or payload.get("id"))


def _snapshot_state(device) -> dict[str, Any]:
    update_info = getattr(device, "firmware_update_info", None)
    return {
        "app_name": APP_NAME,
        "app_version": APP_VERSION,
        "server_url": f"http://{config.server_host}:{config.server_port}",
        "connected": bool(device.connected),
        "port": device.port,
        "device_id": device.device_id,
        "firmware_id": device.firmware_id,
        "auto_connect": bool(getattr(device, "_auto_connect", True)),
        "firmware_update_info": update_info if isinstance(update_info, dict) else None,
        "api_key": config.api_key,
        "is_custom_api_key": config.is_custom_api_key,
        "cors_mode": config.cors_mode,
        "cors_allowed_origins": config.cors_allowed_origins,
        "cors_default_origins": config.default_cors_origins,
        "log_file": str(config.config_dir / "app.log"),
    }


def _dispatch(device, method: str, params: dict[str, Any]) -> Any:
    if method == "get_state":
        return _snapshot_state(device)

    if method == "list_ports":
        return {"ports": device.get_available_ports()}

    if method == "connect":
        return device.connect(port=params.get("port"))

    if method == "disconnect":
        return device.disconnect()

    if method == "set_auto_connect":
        enabled = bool(params.get("enabled", True))
        device.enable_auto_connect(enabled)
        return {"success": True, "auto_connect": enabled}

    if method == "send_command":
        cmd = str(params.get("command") or "")
        allow_admin = bool(params.get("allow_admin", False))
        clean = validate_serial_frame(cmd, allow_admin=allow_admin)
        return device.send_command(clean)

    if method == "query_device_settings":
        return collect_device_settings(device)

    if method == "set_volume":
        return device.set_volume(int(params["value"]))

    if method == "set_brightness":
        return device.set_brightness(int(params["value"]))

    if method == "set_timeout":
        return device.set_timeout(int(params["qr_ms"]), int(params["pf_ms"]))

    if method == "set_ble":
        return device.set_ble(bool(params["enabled"]))

    if method == "activate_buzzer":
        return device.activate_buzzer(1 if params.get("enabled") else 0)

    if method == "change_ble_pin":
        return device.change_ble_pin(str(params["old_pin"]), str(params["new_pin"]))

    if method == "reset_ble_pin":
        return device.reset_ble_pin()

    if method == "set_idle_mode":
        mode = str(params.get("mode") or "SLEEP_WAKE").upper()
        img1 = str(params.get("img1") or "IMG1")
        if mode == "SLEEP_WAKE":
            return device.set_idle_sleep_wake(img1, int(params["sleep_ms"]), int(params["wake_ms"]))
        if mode == "SINGLE":
            return device.set_idle_single(img1)
        if mode == "CYCLE":
            return device.set_idle_cycle(
                img1, int(params["time1_ms"]), str(params.get("img2") or "IMG2"), int(params["time2_ms"])
            )
        if mode == "SLEEP":
            return device.set_idle_sleep(img1, int(params["inactivity_ms"]))
        raise ValueError(f"Unsupported idle mode: {mode}")

    if method == "upload_image":
        jpeg = prepare_device_jpeg(
            str(params["path"]), int(params.get("width", 240)), int(params.get("height", 320))
        )
        return device.upload_image(jpeg)

    if method == "upload_wallpaper":
        jpeg = prepare_device_jpeg(
            str(params["path"]), int(params.get("width", 240)), int(params.get("height", 320))
        )
        return device.upload_wallpaper(jpeg, slot2=bool(params.get("slot2", False)))

    if method == "get_languages":
        return {"languages": get_languages()}

    if method == "build_language_url":
        lang = str(params["language"])
        model = getattr(device, "model", None) or extract_model_code(device.device_id)
        url = build_update_url(model=model, port=device.port, language=lang)
        device.suspend_auto_connect(120)
        if device.connected:
            threading.Thread(target=device.disconnect, daemon=True).start()
        return {"url": url}

    if method == "suspend_and_disconnect":
        duration = int(params.get("duration", 120))
        device.suspend_auto_connect(duration)
        if device.connected:
            threading.Thread(target=device.disconnect, daemon=True).start()
        return {"success": True}

    if method == "regenerate_api_key":
        key = config.regenerate_api_key()
        return {"api_key": key, "is_custom_api_key": False}

    if method == "set_custom_api_key":
        key = config.set_custom_api_key(str(params["key"]))
        return {"api_key": key, "is_custom_api_key": True}

    if method == "set_cors_settings":
        mode = str(params["mode"])
        origins = [str(x) for x in (params.get("origins") or [])]
        config.set_cors_settings(mode, origins)
        return {
            "cors_mode": config.cors_mode,
            "cors_allowed_origins": config.cors_allowed_origins,
            "cors_default_origins": config.default_cors_origins,
        }

    if method == "read_logs":
        n = int(params.get("lines", 80))
        log_file = config.config_dir / "app.log"
        if not log_file.exists():
            return {"text": "Log file does not exist yet."}
        with open(log_file, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        return {"text": "".join(lines[-n:])}

    if method == "check_ota":
        info = _ota_service().check()
        if not info:
            return {"update_available": False, "current_version": APP_VERSION}
        return {
            "update_available": True,
            "current_version": APP_VERSION,
            "latest_version": info.latest_version,
        }

    if method == "install_ota":
        service = _ota_service()
        info = service.pending
        if info is None:
            raise RuntimeError("No verified update is pending; run check_ota first.")
        staged = service.download(
            info,
            on_progress=lambda written, total: _emit(
                {"event": "ota_progress", "data": {"written": written, "total": total}}
            ),
        )
        service.install(staged)
        return {"launched": True, "latest_version": info.latest_version}

    raise ValueError(f"Unknown RPC method: {method}")


def run_headless_rpc() -> int:
    """Start headless Waitress + DeviceManager and process stdin JSON-RPC until EOF."""
    logger.info("Starting headless RPC backend (%s v%s)...", APP_NAME, APP_VERSION)
    server_error: str | None = None
    try:
        start_server_thread()
    except OSError as exc:
        from web_server import port_in_use_message

        server_error = port_in_use_message(exc)
        logger.error(server_error)
    device = get_device_manager()

    original_cb = device._on_status_change

    def _on_status(connected: bool, port: str | None) -> None:
        if original_cb:
            original_cb(connected, port)
        _emit({"event": "status_changed", "data": _snapshot_state(device)})

    device.set_status_callback(_on_status)
    device.start_auto_connect()

    ready = _snapshot_state(device)
    if server_error:
        ready["server_error"] = server_error
    _emit({"event": "ready", "data": ready})

    def _handle_line(raw_line: str) -> None:
        try:
            req = json.loads(raw_line)
        except ValueError:
            logger.warning("Ignoring malformed RPC line (%d chars)", len(raw_line))
            _emit({"id": None, "ok": False, "error": "Malformed JSON request"})
            return
        if not isinstance(req, dict):
            _emit({"id": None, "ok": False, "error": "RPC request must be a JSON object"})
            return
        req_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}
        if not isinstance(params, dict):
            _emit({"id": req_id, "ok": False, "error": "RPC params must be a JSON object"})
            return
        try:
            result = _dispatch(device, method, params)
            _emit({"id": req_id, "ok": True, "result": result})
        except Exception as exc:
            logger.exception("RPC error in %s", method)
            _emit({"id": req_id, "ok": False, "error": str(exc)})

    # Read bytes and decode leniently: one invalid UTF-8 byte must not end the loop.
    for raw in sys.stdin.buffer:
        text = raw.decode("utf-8", errors="replace").strip()
        if not text:
            continue
        # Run potentially blocking serial/network RPCs in worker threads
        threading.Thread(target=_handle_line, args=(text,), daemon=True).start()

    logger.info("stdin closed; shutting down headless backend.")
    try:
        device.disconnect()
    except Exception:
        pass
    return 0

"""
Frontend-agnostic parsing of NiziPOS device responses and upload payload preparation.

Shared by the PyQt6 tray UI (``ui_app``), the headless JSON-RPC bridge
(``backend_rpc``) and the HTTP API (``web_server``) so that every frontend
interprets ``GET_VOLUME`` / ``GET_BRIGHTNESS`` / ``IS_BLE_ON`` /
``IS_BLE_PIN_CHANGED`` / ``GET_IDLE`` replies identically.

Every function here is pure apart from ``collect_device_settings`` (which issues
serial queries through the supplied ``DeviceManager``) and ``prepare_device_jpeg``
(which reads the source file). None of them touch Qt, so they are safe to call
from worker threads.
"""

from __future__ import annotations

import logging
from typing import Any, Mapping

from device_manager import compress_jpeg_for_device

logger = logging.getLogger(__name__)


def _response_text(res: Any) -> str | None:
    """Return the reply text of a successful ``send_command`` result, else ``None``."""
    if not isinstance(res, Mapping) or not res.get("success"):
        return None
    text = res.get("response")
    return text if isinstance(text, str) and text else None


def parse_idle_config(response: str | None) -> dict[str, str]:
    """Parse a ``GET_IDLE`` reply (``key:value`` or ``key=value`` pairs, comma-separated).

    Keys are lower-cased and both keys and values are stripped. Malformed parts
    without a separator are ignored; an empty or non-string reply yields ``{}``.
    """
    result: dict[str, str] = {}
    if not isinstance(response, str) or not response:
        return result
    for part in response.split(","):
        for sep in (":", "="):
            if sep in part:
                key, value = part.split(sep, 1)
                result[key.strip().lower()] = value.strip()
                break
    return result


def parse_level_response(res: Any) -> int | None:
    """Extract the integer level from a ``GET_VOLUME`` / ``GET_BRIGHTNESS`` result.

    The device replies ``VOLUME**<n>`` / ``BRIGHTNESS**<n>``; anything else
    (failure, empty reply, missing or non-numeric level) yields ``None``.
    """
    text = _response_text(res)
    if text is None or "**" not in text:
        return None
    try:
        return int(text.split("**")[1])
    except ValueError:
        return None


def parse_flag_response(res: Any) -> bool | None:
    """Interpret an ``IS_BLE_ON`` / ``IS_BLE_PIN_CHANGED`` result as a boolean.

    ``TRUE`` maps to ``True`` and any other non-empty reply to ``False``. A failed
    command or an empty reply (serial timeout) yields ``None`` so callers never
    mistake a missing answer for a negative one.
    """
    text = _response_text(res)
    if text is None:
        return None
    return text == "TRUE"


def collect_device_settings(device) -> dict[str, Any]:
    """Query the device's runtime settings and return the keys that answered.

    Possible keys: ``volume`` (int), ``brightness`` (int), ``ble`` (bool),
    ``idle`` (dict of ``GET_IDLE`` fields, omitted when empty) and
    ``ble_pin_changed`` (bool). Issues five serial commands; never call it on a
    GUI thread.
    """
    settings: dict[str, Any] = {}

    volume = parse_level_response(device.get_volume())
    if volume is not None:
        settings["volume"] = volume

    brightness = parse_level_response(device.get_brightness())
    if brightness is not None:
        settings["brightness"] = brightness

    ble = parse_flag_response(device.is_ble_on())
    if ble is not None:
        settings["ble"] = ble

    idle = parse_idle_config(_response_text(device.get_idle()))
    if idle:
        settings["idle"] = idle

    pin_changed = parse_flag_response(device.is_ble_pin_changed())
    if pin_changed is not None:
        settings["ble_pin_changed"] = pin_changed

    return settings


def prepare_device_jpeg(image_path: str, width: int, height: int) -> bytes:
    """Read *image_path* and compress it to a baseline JPEG sized for the device screen."""
    with open(image_path, "rb") as f:
        raw = f.read()
    return compress_jpeg_for_device(raw, width, height)

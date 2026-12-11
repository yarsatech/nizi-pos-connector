"""
Serial (UART) device manager for the Nizi POS Connector–attached display.
"""

import io
import logging
import re
import struct
import threading
import time
from typing import Optional

import serial
import serial.tools.list_ports

from ota.firmware_api import check_update_available, extract_model_code

logger = logging.getLogger(__name__)


def _restore_timeout(ser, timeout) -> None:
    """Restore a port's read timeout; the device may have been unplugged mid-transfer."""
    try:
        ser.timeout = timeout
    except Exception as exc:
        logger.debug("Could not restore serial timeout (port gone?): %s", exc)


def _frame_verb(frame: str) -> str:
    """First field of a serial frame (its verb), for logs that must not record payloads."""
    return (frame or "").split("**", 1)[0][:32]

DEVICE_ID_COMMAND = "DEVICE_ID"
FIRMWARE_ID_COMMAND = "FIRMWARE_ID"
# Hardware IDs: `NIZIPOSB3X` / `NIZIPOS_B3X` / `NIZI_POS_B3X` (X = 0–9) — UART protocol.
DEVICE_ID_PATTERN = re.compile(r"NIZI[\s_-]*POS[\s_-]*B3\d", re.IGNORECASE)
DEFAULT_BAUD_RATE = 115200
SERIAL_TIMEOUT = 2  # seconds

# Canonical hardware screen-size groups and per-model capabilities
SCREEN_SIZE_240X320: tuple[int, int] = (240, 320)
SCREEN_SIZE_320X480: tuple[int, int] = (320, 480)
SCREEN_PROFILES: tuple[dict, ...] = (
    {"index": 0, "label": "B30/B31 (240×320)", "size": SCREEN_SIZE_240X320, "models": ("B30", "B31")},
    {"index": 1, "label": "B32/B33 (320×480)", "size": SCREEN_SIZE_320X480, "models": ("B32", "B33")},
)
DEVICE_MODEL_CAPABILITIES: dict[str, dict] = {
    "B30": {"model": "B30", "screen_index": 0, "size": SCREEN_SIZE_240X320, "has_buzzer": True},
    "B31": {"model": "B31", "screen_index": 0, "size": SCREEN_SIZE_240X320, "has_buzzer": False},
    "B32": {"model": "B32", "screen_index": 1, "size": SCREEN_SIZE_320X480, "has_buzzer": True},
    "B33": {"model": "B33", "screen_index": 1, "size": SCREEN_SIZE_320X480, "has_buzzer": False},
}
_WXH_RE = re.compile(r"^\s*(\d+)\s*[x×]\s*(\d+)\s*$", re.IGNORECASE)


def get_device_capabilities(device_id_or_model: Optional[str]) -> Optional[dict]:
    """Return canonical screen profile and buzzer capability for a device ID or model code."""
    model = extract_model_code(device_id_or_model or "")
    if not model:
        return None
    caps = DEVICE_MODEL_CAPABILITIES.get(model)
    return dict(caps) if caps else None


def resolve_screen_dimensions(
    size_spec: Optional[str] = None,
    fallback_index: int = 0,
    cap_bounds: Optional[tuple[int, int]] = None,
) -> tuple[int, int]:
    """Resolve target pixel dimensions from WxH strings, screen profile labels, or model codes."""
    text = (size_spec or "").strip()
    if text:
        m = _WXH_RE.match(text)
        if m:
            w, h = int(m.group(1)), int(m.group(2))
            if cap_bounds:
                min_dim, max_dim = cap_bounds
                if w < min_dim or h < min_dim or w > max_dim or h > max_dim:
                    return SCREEN_SIZE_320X480 if fallback_index == 1 else SCREEN_SIZE_240X320
            return (w, h)

        normalized = text.upper().replace("×", "X")
        if "320X480" in normalized or "3.5" in normalized:
            return SCREEN_SIZE_320X480
        if "240X320" in normalized or "2.8" in normalized:
            return SCREEN_SIZE_240X320
        caps = get_device_capabilities(normalized)
        if caps:
            return caps["size"]

    return SCREEN_SIZE_320X480 if fallback_index == 1 else SCREEN_SIZE_240X320


def compress_jpeg_for_device(
    raw_data: bytes,
    width: int,
    height: int,
    *,
    max_bytes: int = 30 * 1024,
    require_jpeg: bool = False,
    max_input_dim: Optional[int] = None,
) -> bytes:
    """Validate, EXIF-orient, resize, and baseline-JPEG-compress an image for UART upload."""
    if not raw_data:
        raise ValueError("Empty image file.")

    from PIL import Image, ImageOps

    img = Image.open(io.BytesIO(raw_data))
    if require_jpeg and img.format != "JPEG":
        raise ValueError("Invalid JPEG content.")
    if max_input_dim and (img.width > max_input_dim or img.height > max_input_dim):
        raise ValueError(f"Image resolution exceeds {max_input_dim}x{max_input_dim} limit.")

    img = ImageOps.exif_transpose(img)
    if img.mode != "RGB":
        img = img.convert("RGB")
    img = img.resize((width, height), Image.Resampling.LANCZOS)

    quality, jpeg_data = 95, b""
    while quality > 5:
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality, optimize=False)
        jpeg_data = buf.getvalue()
        if len(jpeg_data) <= max_bytes:
            return jpeg_data
        quality -= 5

    raise ValueError("Image complexity exceeds maximum 30KB transmission limit.")

# Image upload constants
IMAGE_START_COMMAND = "START_RTIMAGE"
IMAGE_MAGIC_FRAME = struct.pack("<I", 0xAA55CC33) # 0xAA55CC33
IMAGE_ACK_OK = b"K"
IMAGE_ACK_ERR = b"E"
IMAGE_READY = b"R"

# CH340 Chipset Identifiers (for optimized discovery)
CH340_VID = 0x1A86
CH340_PIDS = [0x7523, 0x5523, 0x5512, 0x7522]

SAFE_TRANSACTION_VERBS = frozenset({
    "QR", "WAIT", "PASS", "FAIL", "INFO", "TEXT", "WARN",
    "IDLE", "IDLE_SINGLE", "IDLE_CYCLE", "IDLE_SLEEP", "IDLE_SLEEP_WAKE",
    "WAKE", "VOLUME", "BRIGHTNESS", "SCREENTIME", "TIMEOUT",
    "ACTIVATE_BUZZER", "DO_BLE_MODE_ENABLE", "BLE_OFF",
    "GET_VOLUME", "GET_BRIGHTNESS", "GET_IDLE",
    "IS_BLE_ON", "IS_BLE_PIN_CHANGED", "DEVICE_ID", "FIRMWARE_ID",
})

RESTRICTED_ADMIN_VERBS = frozenset({
    "RESET", "FORMAT", "BLE_CHG_PIN", "BLE_RESET_PIN",
    "START_RTIMAGE", "IMAGE_UPLOAD", "IMAGE_UPLOAD_2",
})

ALLOWED_SERIAL_VERBS = SAFE_TRANSACTION_VERBS | RESTRICTED_ADMIN_VERBS

_CONTROL_CHARS = re.compile(r"[\r\n\x00-\x1f\x7f]")


_BLE_PIN_ERROR_WORDS = ("ERROR", "FAIL", "WRONG", "INVALID")
MAX_FRAME_LENGTH = 4096
MAX_FRAME_FIELDS = 8


def validate_serial_frame(command: str, allow_admin: bool = True) -> str:
    """
    Validate command frame before sending over UART.
    Enforces protocol syntax, rejects control characters and unapproved verbs,
    and guards against delimiter injection breakouts.
    Optionally blocks administrative or binary framing verbs when invoked from network API.
    """
    if not isinstance(command, str) or not command.strip():
        raise ValueError("Command cannot be empty")

    clean_cmd = command.strip()

    # Reject newlines, CR, NUL, and other control characters that break UART framing
    if _CONTROL_CHARS.search(clean_cmd):
        raise ValueError("Command contains illegal control characters")

    # Command protocol format: VERB**param1**param2... or VERB:key=val
    parts = clean_cmd.split("**")
    verb = parts[0].split(":")[0].strip()
    if verb not in ALLOWED_SERIAL_VERBS:
        raise ValueError(f"Verb '{verb}' is not permitted")

    if not allow_admin and verb in RESTRICTED_ADMIN_VERBS:
        raise ValueError(f"Verb '{verb}' requires dedicated administrative authorization")

    # Enforce frame and field length boundaries (bounds UART lock hold time at 115200 baud)
    if len(clean_cmd) > MAX_FRAME_LENGTH:
        raise ValueError(f"Command exceeds maximum frame length ({MAX_FRAME_LENGTH})")
    if len(parts) - 1 > MAX_FRAME_FIELDS:
        raise ValueError(f"Command exceeds maximum field count ({MAX_FRAME_FIELDS})")
    for idx, field in enumerate(parts[1:], start=1):
        if len(field) > 1024:
            raise ValueError(f"Field {idx} exceeds maximum allowed length (1024)")

    return clean_cmd



class DeviceManager:
    """Thread-safe UART communication with the connected display."""

    def __init__(self):
        self._serial: Optional[serial.Serial] = None
        self._lock = threading.Lock()
        self._port: Optional[str] = None
        self._device_id: Optional[str] = None
        self._firmware_id: Optional[str] = None
        self._firmware_update_info: Optional[dict] = None  # cached update check result
        self._connected = False
        self._auto_connect = True  # Flag to enable/disable auto-connection polling
        self._auto_connect_suspend_until = 0.0
        self._on_status_change = None  # callback(connected: bool, port: str | None)

    # ── Properties ──────────────────────────────────────────────────────

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def port(self) -> Optional[str]:
        return self._port

    @property
    def device_id(self) -> Optional[str]:
        return self._device_id

    @property
    def model(self) -> Optional[str]:
        return extract_model_code(self._device_id) if self._device_id else None

    @property
    def capabilities(self) -> Optional[dict]:
        """Hardware screen-size group and buzzer profile for the connected device."""
        return get_device_capabilities(self._device_id)

    @property
    def firmware_id(self) -> Optional[str]:
        return self._firmware_id

    @property
    def firmware_update_info(self) -> Optional[dict]:
        """Cached result of the last firmware update check, or None if not yet run."""
        return self._firmware_update_info

    def enable_auto_connect(self, enabled: bool):
        """Enable or disable the background auto-connect polling logic."""
        self._auto_connect = enabled
        logger.info(f"Auto-connect polling set to: {enabled}")

    def suspend_auto_connect(self, duration_sec: int):
        """Temporarily suspend auto-connect polling for the given duration."""
        self._auto_connect_suspend_until = time.time() + duration_sec
        logger.info(f"Auto-connect suspended for {duration_sec} seconds")

    def set_status_callback(self, callback):
        """Set a callback for connection status changes: callback(connected, port)."""
        self._on_status_change = callback

    def _notify_status(self):
        if self._on_status_change:
            try:
                self._on_status_change(self._connected, self._port)
            except Exception:
                pass

    def start_auto_connect(self):
        """Start a background thread that polls for the device if disconnected."""
        def _poll():
            while True:
                try:
                    if self._auto_connect and time.time() > self._auto_connect_suspend_until:
                        if not self.connected:
                            port = self.auto_detect()
                            if port and not self.connected:
                                self.connect(port)
                        else:
                            # Check if the currently connected port is physically still attached
                            active_ports = [p.device for p in serial.tools.list_ports.comports()]
                            if self.port not in active_ports:
                                logger.warning(f"Device physically unplugged: {self.port}")
                                self.disconnect()
                except Exception:
                    # A driver or enumeration error must never end auto-connect for the session.
                    logger.exception("Auto-connect poll failed; retrying")
                time.sleep(3)

        t = threading.Thread(target=_poll, daemon=True, name="auto-connect")
        t.start()

    # ── Connection ──────────────────────────────────────────────────────

    def auto_detect(self) -> Optional[str]:
        """
        Scan COM ports, prioritizing CH340 chipsets.
        Sends DEVICE_ID and returns the port that responds with NIZI_POS_B31.
        """
        all_ports = serial.tools.list_ports.comports()
        
        # 1. Prioritize ports with CH340 VID/PID or "CH340" in description
        priority_ports = []
        other_ports = []
        
        for p in all_ports:
            is_ch340 = (
                p.vid == CH340_VID or 
                (p.pid in CH340_PIDS) or 
                "CH340" in (p.description or "").upper() or
                "CH340" in (p.hwid or "").upper()
            )
            if is_ch340:
                priority_ports.append(p)
            else:
                other_ports.append(p)

        # 2. Probe priority ports first
        for p in priority_ports:
            port_name = self._probe_port(p.device)
            if port_name:
                return port_name

        # 3. Fallback to other ports if priority ones didn't work
        # (Optional: user's environment might have multiple ports and they want it fast, 
        # so we only probe others if no priority ports were even found)
        if not priority_ports:
            logger.info("No CH340 devices matched, scanning other ports...")
            for p in other_ports:
                port_name = self._probe_port(p.device)
                if port_name:
                    return port_name
        
        return None

    def get_available_ports(self) -> list[dict]:
        """
        Return a list of available serial ports with metadata.
        Each entry: {"port": str, "description": str, "is_ch340": bool}
        """
        ports = []
        for p in serial.tools.list_ports.comports():
            is_ch340 = (
                p.vid == CH340_VID or 
                (p.pid in CH340_PIDS) or 
                "CH340" in (p.description or "").upper() or
                "CH340" in (p.hwid or "").upper()
            )
            ports.append({
                "port": p.device,
                "description": p.description,
                "is_ch340": is_ch340
            })
        return ports

    def _probe_port(self, device: str) -> Optional[str]:
        """Internal helper to probe a specific port for the device ID."""
        try:
            logger.info(f"Probing {device} ...")
            ser = serial.Serial(
                device,
                baudrate=DEFAULT_BAUD_RATE,
                timeout=SERIAL_TIMEOUT,
            )
            time.sleep(0.1)  # let device settle

            ser.reset_input_buffer()
            ser.write((DEVICE_ID_COMMAND + "\n").encode("utf-8"))
            ser.flush()

            device_id, response = self._read_device_id_from_serial(ser)
            # Use ASCII arrows to avoid mojibake in some Windows consoles/log viewers.
            logger.info(f"  <- {response!r}")

            if device_id:
                ser.close()
                return device

            ser.close()
        except (serial.SerialException, OSError) as exc:
            logger.debug(f"  skip {device}: {exc}")
        return None

    def _extract_device_id(self, response: str) -> Optional[str]:
        if not response:
            return None
        m = DEVICE_ID_PATTERN.search(response)
        if not m:
            return None
        return re.sub(r"[\s_-]+", "", m.group(0).upper())

    def _read_device_id_from_serial(self, ser) -> tuple[Optional[str], str]:
        """Read DEVICE_ID response, draining any buffered leading lines safely."""
        response = ser.readline().decode("utf-8", errors="ignore").strip()
        device_id = self._extract_device_id(response)
        if device_id:
            return device_id, response

        attempts = 0
        while attempts < 3:
            waiting = getattr(ser, "in_waiting", 0)
            if not isinstance(waiting, int) or waiting <= 0:
                break
            attempts += 1
            next_line = ser.readline().decode("utf-8", errors="ignore").strip()
            if not next_line:
                continue
            response = next_line
            device_id = self._extract_device_id(next_line)
            if device_id:
                return device_id, response

        return None, response

    def _query_device_id(self) -> Optional[str]:
        """
        Query current connected serial for DEVICE_ID and return normalized value
        like NIZIPOSB31, or None on failure.
        """
        if not self._serial or not self._serial.is_open:
            return None
        try:
            self._serial.reset_input_buffer()
            self._serial.write((DEVICE_ID_COMMAND + "\n").encode("utf-8"))
            self._serial.flush()
            device_id, _ = self._read_device_id_from_serial(self._serial)
            return device_id
        except Exception:
            return None

    def _query_firmware_id(self) -> Optional[str]:
        """
        Query the connected device for its firmware version string.
        Returns the clean version as 'major.minor.patch' (e.g. '2.0.0'), or None.
        Any pre-release suffix (e.g. '-rc.2') is stripped.
        """
        if not self._serial or not self._serial.is_open:
            return None
        try:
            self._serial.reset_input_buffer()
            self._serial.write((FIRMWARE_ID_COMMAND + "\n").encode("utf-8"))
            self._serial.flush()
            response = self._serial.readline().decode("utf-8", errors="ignore").strip()
            if not response:
                return None
            fw = response
            # Strip leading 'V'/'v' prefix
            if fw.lower().startswith("v"):
                fw = fw[1:]
            # Strip any pre-release suffix (e.g. '-rc.2', '-beta.1')
            if "-" in fw:
                fw = fw.split("-", 1)[0]
            # Validate SemVer format (e.g. X.Y.Z)
            if not re.match(r"^\d+\.\d+\.\d+$", fw):
                logger.warning(f"Invalid firmware ID format received: {fw!r}")
                return None

            logger.info(f"Firmware ID: {fw!r}")
            return fw
        except Exception as exc:
            logger.debug(f"Firmware ID query failed: {exc}")
            return None

    def connect(self, port: Optional[str] = None) -> dict:
        """
        Connect to the device.  If *port* is None, auto-detect is used.
        Returns {"success": bool, "port": str | None, "error": str | None}.
        """
        if port is None:
            if self.connected:
                return {"success": True, "port": self._port, "device_id": self._device_id, "error": None}
            # Probe without holding the command lock: probing takes ~2 s per port.
            port = self.auto_detect()
            if port is None:
                return {
                    "success": False,
                    "port": None,
                    "error": "No matching display device found on any COM port.",
                }

        with self._lock:
            if self._connected:
                return {"success": True, "port": self._port, "device_id": self._device_id, "error": None}

            try:
                self._serial = serial.Serial(
                    port,
                    baudrate=DEFAULT_BAUD_RATE,
                    timeout=SERIAL_TIMEOUT,
                )
                time.sleep(0.1)
                self._device_id = self._query_device_id()
                self._firmware_id = self._query_firmware_id()
                self._port = port
                self._connected = True
                logger.info(f"Connected to {port} (device={self._device_id or 'unknown'}, firmware={self._firmware_id or 'unknown'})")
                self._notify_status()
                # Kick off firmware update check in background (non-blocking)
                threading.Thread(
                    target=self._background_firmware_check,
                    daemon=True,
                    name="firmware-update-check",
                ).start()
                return {"success": True, "port": port, "device_id": self._device_id, "firmware_id": self._firmware_id, "error": None}
            except (serial.SerialException, OSError) as exc:
                self._teardown_locked(f"connect to {port} failed: {exc}")
                return {"success": False, "port": port, "device_id": None, "error": str(exc)}

    def _teardown_locked(self, reason: str) -> None:
        """Close the port and clear all connection state. Caller must hold ``_lock``."""
        if self._serial is not None:
            try:
                self._serial.close()
            except Exception:
                pass
        was_connected = self._connected
        self._serial = None
        self._port = None
        self._device_id = None
        self._firmware_id = None
        self._firmware_update_info = None
        self._connected = False
        logger.info("Disconnected (%s)", reason)
        if was_connected:
            self._notify_status()

    def disconnect(self) -> dict:
        """Disconnect from the device."""
        with self._lock:
            was_connected = self._connected
            self._teardown_locked("requested")
            if not was_connected:
                self._notify_status()
            return {"success": True}

    def _background_firmware_check(self):
        """
        Run in a daemon thread after connect. Queries the Yarsa Tech firmware
        API to check if a newer firmware is available for this device.
        Caches the result in self._firmware_update_info.
        """
        # Snapshot values we need — avoid holding the lock during HTTP
        device_id = self._device_id
        firmware_id = self._firmware_id
        port = self._port

        if not device_id or not firmware_id:
            logger.debug("Skipping firmware update check: no device_id or firmware_id")
            return

        logger.info(f"Checking firmware update for {device_id} (installed: {firmware_id})")
        result = check_update_available(device_id, firmware_id, port)
        with self._lock:
            if not (self._connected and self._port == port and self._device_id == device_id):
                logger.debug("Discarding firmware check result for %s: device changed", device_id)
                return
            self._firmware_update_info = result

        if result.get("update_available"):
            logger.info(
                f"Firmware update available: {result['installed']} → {result['latest_clean']} "
                f"| {result['update_url']}"
            )
            # Re-emit status so UI/WebSocket picks up the update badge
            self._notify_status()
        elif result.get("error"):
            logger.debug(f"Firmware update check: {result['error']}")

    # ── Commands ────────────────────────────────────────────────────────

    def _get_expected_ack(self, command: str) -> Optional[str]:
        """Map a command to its expected acknowledgment string."""
        prefix = command.split("**")[0].split(":")[0].strip()
        
        mapping = {
            "IDLE_SINGLE": "MODE_SINGLE_OK",
            "IDLE_CYCLE": "MODE_CYCLE_OK",
            "IDLE_SLEEP": "MODE_SLEEP_OK",
            "IDLE_SLEEP_WAKE": "MODE_SLEEP_WAKE_OK",
            "DEVICE_ID": None,
            "FIRMWARE_ID": None,
            "GET_IDLE": None,
            "GET_VOLUME": None,
            "GET_BRIGHTNESS": None,
            "IS_BLE_ON": None,
            "IS_BLE_PIN_CHANGED": None,
            "BLE_CHG_PIN": None,
            "BLE_RESET_PIN": None,
            "DO_BLE_MODE_ENABLE": "BLE_ON_OK",
            "START_RTIMAGE": None,
            "IMAGE_UPLOAD": "READY",
            "IMAGE_UPLOAD_2": "READY",
        }
        
        if prefix in mapping:
            return mapping[prefix]
            
        return f"{prefix}_OK"

    def send_command(self, command: str) -> dict:
        """
        Send a text command to the device (newline-terminated) and wait for the expected ACK/response.
        Returns {"success": bool, "response": str | None, "error": str | None}.
        """
        try:
            valid_cmd = validate_serial_frame(command)
        except ValueError as err:
            logger.warning("Rejected invalid serial frame: %s", err)
            return {"success": False, "response": None, "error": str(err)}

        with self._lock:
            if not self._connected or not self._serial or not self._serial.is_open:
                return {"success": False, "response": None, "error": "Device not connected."}
            try:
                self._serial.reset_input_buffer()
                self._serial.write((valid_cmd + "\n").encode("utf-8"))
                self._serial.flush()
                # Payment frames carry amounts, merchant names and QR payloads: the log keeps
                # only the verb at INFO; full frames are DEBUG-only.
                logger.info("Sent: %s (%d chars)", _frame_verb(valid_cmd), len(valid_cmd))
                logger.debug("Sent frame: %r", valid_cmd)

                # Read response line
                response = self._serial.readline().decode("utf-8", errors="ignore").strip()
                logger.info("  <- %s", _frame_verb(response) or "(no reply)")
                logger.debug("  <- frame: %r", response)
                
                # Check for expected ACK
                expected_ack = self._get_expected_ack(command)
                if expected_ack:
                    if response == expected_ack:
                        return {"success": True, "response": response, "error": None}
                    else:
                        return {
                            "success": False,
                            "response": response,
                            "error": f"Unexpected ACK: expected {expected_ack}, got {response}."
                        }
                else:
                    # For query commands returning variable state, return the response line itself
                    return {"success": True, "response": response, "error": None}
                    
            except Exception as exc:
                logger.error(f"Send error: {exc}")
                self._teardown_locked(f"I/O error: {exc}")
                return {"success": False, "response": None, "error": str(exc)}

    # ── Convenience command helpers ─────────────────────────────────────

    def send_idle(self):
        return self.send_command("IDLE")

    def send_text(self, title: str, subtitle: str, message: str):
        return self.send_command(f"TEXT**{title}**{subtitle}**{message}")

    def send_qr(self, amount: str, scan_text: str, payload: str):
        return self.send_command(f"QR**{amount}**{scan_text}**{payload}")

    def send_wait(self, amount: str, message: str):
        return self.send_command(f"WAIT**{amount}**{message}")

    def send_pass(self, title: str, message: str):
        return self.send_command(f"PASS**{title}**{message}")

    def send_fail(self, amount: str, message: str):
        return self.send_command(f"FAIL**{amount}**{message}")

    def send_warn(self, title: str, message: str):
        return self.send_command(f"WARN**{title}**{message}")

    def send_info(self, title: str, message: str):
        return self.send_command(f"INFO**{title}**{message}")

    def send_reset(self):
        return self.send_command("RESET")

    def send_format(self):
        return self.send_command("FORMAT")

    def send_wake(self):
        return self.send_command("WAKE")

    def set_volume(self, value: int):
        return self.send_command(f"VOLUME**{value}")

    def get_volume(self):
        """Query speaker volume level from the device."""
        return self.send_command("GET_VOLUME")

    def set_brightness(self, value: int):
        return self.send_command(f"BRIGHTNESS**{value}")

    def get_brightness(self):
        """Query LCD backlight brightness level from the device."""
        return self.send_command("GET_BRIGHTNESS")

    # ── Timeout & Buzzer ────────────────────────────────────────────────

    def set_timeout(self, qr_ms: int = 300000, pf_ms: int = 20000):
        """Set screen timeouts: QR display and Pass/Fail display (in milliseconds)."""
        return self.send_command(f"TIMEOUT**{qr_ms}**{pf_ms}")

    def activate_buzzer(self, enabled: int = 1):
        """Enable (1) or disable (0) the buzzer. B30 has buzzer disabled by default."""
        return self.send_command(f"ACTIVATE_BUZZER**{enabled}")

    # ── Bluetooth ───────────────────────────────────────────────────────

    def set_ble(self, enabled: bool):
        """Enable or disable Bluetooth (DO_BLE_MODE_ENABLE / BLE_OFF)."""
        return self.send_command("DO_BLE_MODE_ENABLE" if enabled else "BLE_OFF")

    def is_ble_on(self):
        """Query whether BLE stack is currently running. Returns TRUE or FALSE."""
        return self.send_command("IS_BLE_ON")

    def is_ble_pin_changed(self):
        """Query whether the user has changed the default BLE PIN. Returns TRUE or FALSE."""
        return self.send_command("IS_BLE_PIN_CHANGED")

    @staticmethod
    def _ble_pin_outcome(res: dict) -> dict:
        """PIN verbs have no fixed ACK; treat an error word in the reply as failure."""
        reply = (res.get("response") or "").upper()
        if res.get("success") and any(word in reply for word in _BLE_PIN_ERROR_WORDS):
            return {**res, "success": False, "error": res.get("response")}
        return res

    def change_ble_pin(self, old_pin: str, new_pin: str):
        """Change the BLE PIN after verifying the current active PIN. Device reboots on success."""
        return self._ble_pin_outcome(self.send_command(f"BLE_CHG_PIN**{old_pin}**{new_pin}"))

    def reset_ble_pin(self):
        """Reset the BLE PIN to the default MAC-derived PIN. Device reboots on success."""
        return self._ble_pin_outcome(self.send_command("BLE_RESET_PIN"))

    # ── Idle mode commands ──────────────────────────────────────────────

    def get_idle(self):
        """Query the current idle configuration from the device."""
        return self.send_command("GET_IDLE")

    def set_idle_single(self, image_name: str = "IMG1"):
        """Fixed static background image idle mode."""
        return self.send_command(f"IDLE_SINGLE**{image_name}")

    def set_idle_cycle(self, img1: str = "IMG1", time1: int = 60000,
                       img2: str = "IMG2", time2: int = 60000):
        """Alternate between two images at defined intervals (ms)."""
        return self.send_command(f"IDLE_CYCLE**{img1}**{time1}**{img2}**{time2}")

    def set_idle_sleep(self, image_name: str = "IMG1", inactivity_ms: int = 30000):
        """Set idle mode to Sleep with persistent image name and inactivity timeout (ms)."""
        inactivity_ms = max(30000, inactivity_ms)
        return self.send_command(f"IDLE_SLEEP**{image_name}**{inactivity_ms}")

    def set_screentime(self, seconds: int = 30):
        """Set inactivity sleep timer in seconds (Min: 30s, Max: 300s, 0 to disable)."""
        return self.send_command(f"SCREENTIME**{seconds}")

    def set_idle_sleep_wake(self, image_name: str = "IMG1", sleep_ms: int = 30000, wake_ms: int = 120000):
        """Auto-cycle between Wake and Sleep states: IDLE_SLEEP_WAKE**[ImageName]**[SleepMS]**[WakeMS]."""
        sleep_ms = max(30000, sleep_ms)
        return self.send_command(f"IDLE_SLEEP_WAKE**{image_name}**{sleep_ms}**{wake_ms}")

    # ── Image upload ────────────────────────────────────────────────────

    def _upload_image_protocol(self, start_command: str, jpeg_data: bytes) -> dict:
        """
        Shared binary upload protocol for all image upload commands.
          1. Send start_command\\n
          2. Send MAGIC_FRAME (4 bytes) + JPEG length (4 bytes, little-endian)
          3. Wait for 'R' ready acknowledgement
          4. Send JPEG binary data
          5. Wait for 'K' (success) or 'E' (error)
        """
        with self._lock:
            if not self._connected or not self._serial or not self._serial.is_open:
                return {"success": False, "error": "Device not connected."}

            ser = self._serial
            orig_timeout = ser.timeout
            try:
                ser.timeout = 15.0
                ser.reset_input_buffer()

                # Step 1 – start command
                ser.write((start_command + "\n").encode("utf-8"))
                ser.flush()
                logger.info(f"Image upload: sent {start_command}")

                # The device needs time to create xTaskCreate and get ready
                time.sleep(0.15)

                # Step 2 – magic frame + length
                length_bytes = struct.pack("<I", len(jpeg_data))
                ser.write(IMAGE_MAGIC_FRAME + length_bytes)
                ser.flush()
                logger.info(f"Image upload: sent header (size={len(jpeg_data)})")

                # Step 3 – wait for ready signal
                time.sleep(0.1) # Wait slightly just in case
                ready = ser.read(1)
                if ready != IMAGE_READY:
                    # Let's read a little more to see if it's a longer message like 'FAIL'
                    time.sleep(0.1)
                    rest = ser.read(ser.in_waiting) if ser.in_waiting else b""
                    return {
                        "success": False,
                        "error": f"Device not ready (got {(ready + rest)!r}).",
                    }
                logger.info("Image upload: device ready")

                # Step 4 – send JPEG binary data in chunks
                chunk_size = 1024
                offset = 0
                while offset < len(jpeg_data):
                    chunk = jpeg_data[offset : offset + chunk_size]
                    ser.write(chunk)
                    offset += len(chunk)
                ser.flush()
                logger.info("Image upload: binary data sent")

                # Step 5 – wait for acknowledgement
                ack = ser.read(1)
                if ack == IMAGE_ACK_OK:
                    logger.info("Image upload: SUCCESS")
                    return {"success": True, "error": None}
                elif ack == IMAGE_ACK_ERR:
                    return {"success": False, "error": "Device reported image error."}
                else:
                    return {
                        "success": False,
                        "error": f"Unexpected ack: {ack!r}",
                    }

            except Exception as exc:
                logger.error(f"Image upload error: {exc}")
                self._teardown_locked(f"I/O error: {exc}")
                return {"success": False, "error": str(exc)}
            finally:
                if self._serial is ser:
                    _restore_timeout(ser, orig_timeout)

    def upload_image(self, jpeg_data: bytes) -> dict:
        """Upload a JPEG image for real-time display (START_RTIMAGE)."""
        return self._upload_image_protocol(IMAGE_START_COMMAND, jpeg_data)

    def upload_wallpaper(self, jpeg_data: bytes, slot2: bool = False, progress_callback = None) -> dict:
        """
        Upload persistent wallpaper image (IMG1.jpg or IMG2.jpg) using the ESP32 chunked CRC32 protocol.
        """
        import zlib
        with self._lock:
            if not self._connected or not self._serial or not self._serial.is_open:
                return {"success": False, "error": "Device not connected."}

            ser = self._serial
            orig_timeout = ser.timeout
            try:
                ser.timeout = 5.0  # 5 seconds is plenty for individual chunk validation and read
                ser.reset_input_buffer()

                # Step 1: Send start command
                cmd = f"IMAGE_UPLOAD_2:{len(jpeg_data)}" if slot2 else f"IMAGE_UPLOAD:{len(jpeg_data)}"
                ser.write((cmd + "\n").encode("utf-8"))
                ser.flush()
                logger.info(f"Wallpaper upload: sent {cmd}")

                # Step 2: Wait for READY response
                start_time = time.time()
                ready_received = False
                while time.time() - start_time < 3.0:
                    if ser.in_waiting:
                        line = ser.readline().decode("utf-8", errors="ignore").strip()
                        if "READY" in line:
                            ready_received = True
                            break
                    time.sleep(0.05)

                if not ready_received:
                    return {"success": False, "error": "Device did not respond with READY."}
                logger.info("Wallpaper upload: device is READY")

                # Step 3: Send in chunks of 512 bytes
                chunk_size = 512
                offset = 0
                while offset < len(jpeg_data):
                    chunk = jpeg_data[offset : offset + chunk_size]
                    length = len(chunk)
                    
                    # Compute CRC32
                    crc = zlib.crc32(chunk) & 0xFFFFFFFF
                    crc_hex = f"{crc:08X}"

                    # Send CHUNK command
                    chunk_cmd = f"CHUNK:{offset},{length},{crc_hex}\n"
                    ser.write(chunk_cmd.encode("utf-8"))
                    ser.flush()

                    # Wait for CHUNK_START
                    start_time = time.time()
                    start_received = False
                    while time.time() - start_time < 3.0:
                        if ser.in_waiting:
                            line = ser.readline().decode("utf-8", errors="ignore").strip()
                            if "CHUNK_START" in line:
                                start_received = True
                                break
                        time.sleep(0.01)

                    if not start_received:
                        return {"success": False, "error": f"Device failed to prompt CHUNK_START at offset {offset}"}

                    # Send raw binary chunk data
                    ser.write(chunk)
                    ser.flush()

                    # Wait for CHUNK_OK
                    start_time = time.time()
                    ok_received = False
                    while time.time() - start_time < 3.0:
                        if ser.in_waiting:
                            line = ser.readline().decode("utf-8", errors="ignore").strip()
                            if "CHUNK_OK" in line:
                                ok_received = True
                                break
                            elif "CHUNK_FAIL" in line:
                                break
                        time.sleep(0.01)

                    if not ok_received:
                        return {"success": False, "error": f"Chunk verify failed at offset {offset}"}

                    offset += length
                    if progress_callback:
                        progress_callback(offset, len(jpeg_data))

                # Step 4: Wait for UPLOAD_DONE
                start_time = time.time()
                done_received = False
                while time.time() - start_time < 5.0:
                    if ser.in_waiting:
                        line = ser.readline().decode("utf-8", errors="ignore").strip()
                        if "UPLOAD_DONE" in line:
                            done_received = True
                            break
                    time.sleep(0.05)

                if not done_received:
                    logger.warning("All chunks sent OK but did not see UPLOAD_DONE confirmation.")

                logger.info("Wallpaper upload: SUCCESS")
                return {"success": True, "error": None}

            except Exception as exc:
                logger.error(f"Wallpaper upload error: {exc}")
                self._teardown_locked(f"I/O error: {exc}")
                return {"success": False, "error": str(exc)}
            finally:
                if self._serial is ser:
                    _restore_timeout(ser, orig_timeout)


# Nizi POS Connector API Documentation

The Nizi POS Connector background service exposes a REST API on `http://127.0.0.1:9121` for controlling the connected UART display device.

## Authentication

Every REST and WebSocket request to `http://127.0.0.1:9121` requires authentication via the `X-API-Key` HTTP header.

| Header | Description |
| :--- | :--- |
| `X-API-Key` | Your installation API token. |

### API Key Options

1. **Generated key (default):** on first launch the app generates a random 256-bit key, stored encrypted (Windows DPAPI; POSIX file mode `0600`). Copy it from **Settings → Copy Key**.
2. **Custom key:** for several checkout lanes sharing one integration key, use **Settings → Set Custom Key**. A custom key must be 16 to 128 characters, mix letters with digits or symbols, and must not be a sequence (`1234`, `abcd`) or a repeated pattern (`a1a1a1a1`). Clients using the previous key must be updated.

---

## Endpoints

### 1. Connection Status
**`GET /api/status`**  
Returns the current connection state.

**Response (JSON):**
```json
{
  "connected": true,
  "port": "COM15",
  "device_id": "NIZIPOSB31",
  "firmware_id": "2.0.0"
}
```

---

### 2. Connect Device
**`POST /api/connect`**  
Triggers a connection attempt.

**Body (JSON):**
```json
{
  "port": "COM3"
}
```
*Note: Set `"port": null` for auto-detect.*

**Response (JSON):**
```json
{
  "success": true,
  "port": "COM3",
  "device_id": "NIZIPOSB31",
  "firmware_id": "2.0.0",
  "error": null
}
```

---

### 3. Disconnect Device
**`POST /api/disconnect`**  
Safely closes the serial connection.

---

### 4. Send Transaction Command
**`POST /api/command`**  
Dispatches an authenticated, allowlisted operational command frame to the connected serial display device (e.g. displaying dynamic QR codes, payment status screens, text, or device wake/idle states).

Commands are validated before they reach the device:

- Control characters (line breaks, null bytes) are rejected with `400`.
- Only display and status verbs are accepted: `QR`, `WAIT`, `PASS`, `FAIL`, `INFO`, `TEXT`, `WARN`, the `IDLE` variants, `WAKE`, `VOLUME`, `BRIGHTNESS`, `SCREENTIME`, `TIMEOUT`, `ACTIVATE_BUZZER`, BLE on/off, and the read-only queries. Maintenance verbs (`RESET`, `FORMAT`, PIN changes, image uploads) are available only from the desktop app or their dedicated endpoints.

**Headers:**
```http
X-API-Key: your_installation_api_key
Content-Type: application/json
```

**Body (JSON):**
```json
{
  "command": "QR**150.00**SCAN TO PAY**upi://pay?pa=merchant@bank&pn=Merchant&am=150.00"
}
```

**Responses:**
- `200 OK`: Command accepted and transmitted over serial.
  ```json
  {
    "success": true,
    "response": "QR_OK",
    "error": null
  }
  ```
- `400 Bad Request`: Command contains illegal control characters or unpermitted verb.
  ```json
  {
    "success": false,
    "error": "Verb 'XYZ' is not permitted"
  }
  ```
- `401 Unauthorized`: Missing or invalid `X-API-Key`.
  ```json
  {
    "success": false,
    "error": "Unauthorized"
  }
  ```

---

### 5. Settings
**`GET /api/settings`**  
Queries the current device parameters (volume, brightness, BLE status, and idle configuration).

**Response (JSON):**
```json
{
  "success": true,
  "settings": {
    "volume": 80,
    "brightness": 100,
    "ble": true,
    "idle_config": {
      "mode": "SINGLE",
      "image_name": "IMG1"
    }
  }
}
```

**`POST /api/settings`**  
Updates device parameters.

**Body (JSON):**
```json
{
  "volume": 80,
  "brightness": 100,
  "screentime": 300
}
```

---

### 6. Upload Image
**`POST /api/upload-image`**  
Uploads and displays a JPEG image.

**Form Data:**
- `image`: Binary JPEG file.
- `size`: (Optional) Target size, e.g., `"320x480"`.

---

### 7. Firmware Info
**`GET /api/firmware`**  
Returns the connected device's firmware version and update URL.

**Response (JSON):**
```json
{
  "connected": true,
  "device_id": "NIZIPOSB31",
  "firmware_id": "2.0.0",
  "update_url": "https://github.com/yarsatech/nizi-pos-connector/releases?q=firmware+NIZIPOSB31"
}
```

---

### 8. Set Screen Timeouts
**`POST /api/timeout`**  
Configures screen timeouts to prevent burn-in. QR and Pass/Fail screens auto-return to Idle.

**Body (JSON):**
```json
{
  "qr_timeout": 300,
  "pf_timeout": 20
}
```
*Values are in seconds (1–3600).*

---

### 9. Buzzer Control
**`POST /api/buzzer`**  
Enable or disable the buzzer. B30 and B32 devices have the buzzer disabled by default.

**Body (JSON):**
```json
{
  "enabled": 1
}
```
*Set `0` to disable, `1` to enable.*

---

### 10. Buzzer Test
**`POST /api/buzzer-test`**  
Triggers a diagnostic buzzer test (BUZZERTEST command).

---

### 11. Bluetooth Control
**`POST /api/ble`**  
Enable or disable Bluetooth Low Energy on the device (`DO_BLE_MODE_ENABLE` / `BLE_OFF`).

**Body (JSON):**
```json
{
  "enabled": true
}
```
*Set `true` to turn ON, `false` to turn OFF.*

---

### 12. Set Idle Mode
**`POST /api/idle-mode`**  
Configures the device idle/inactivity behavior.

**Modes:**

**SINGLE** — Fixed static background image:
```json
{
  "mode": "SINGLE",
  "image_name": "IMG1"
}
```

**CYCLE** — Alternate between two images:
```json
{
  "mode": "CYCLE",
  "img1": "IMG1",
  "time1": 60000,
  "img2": "IMG2",
  "time2": 60000
}
```
*Durations are in milliseconds.*

**SLEEP** — Turn off backlight after inactivity:
```json
{
  "mode": "SLEEP",
  "image_name": "IMG1",
  "inactivity_ms": 30000
}
```

**SLEEP_WAKE** — Scheduled sleep/wake cycle:
```json
{
  "mode": "SLEEP_WAKE",
  "image_name": "IMG1",
  "sleep_ms": 30000,
  "wake_ms": 120000
}
```

---

### 13. Get Idle Mode
**`GET /api/get-idle`** or **`POST /api/get-idle`**  
Queries the current idle configuration from the device (`GET_IDLE`).

---

### 14. Upload Idle Image
**`POST /api/upload-idle-image`**  
Uploads a persistent image for idle display modes (IMG1 or IMG2).

**Form Data:**
- `image`: Binary JPEG file.
- `slot`: `"1"` for IMG1 (primary), `"2"` for IMG2 (secondary, used by CYCLE mode).
- `size`: (Optional) Target size, e.g., `"320x480"`.

---

### 15. Query Bluetooth Status
**`GET /api/get-ble`** or **`POST /api/get-ble`**  
Queries whether the BLE stack is currently active (via `IS_BLE_ON`).

**Response (JSON):**
```json
{
  "success": true,
  "response": "TRUE",
  "ble_on": true,
  "error": null
}
```

---

### 16. Query Volume Level
**`GET /api/get-volume`** or **`POST /api/get-volume`**  
Queries the device speaker volume (via `GET_VOLUME`).

**Response (JSON):**
```json
{
  "success": true,
  "response": "VOLUME**80",
  "volume": 80,
  "error": null
}
```

---

### 17. Query Brightness Level
**`GET /api/get-brightness`** or **`POST /api/get-brightness`**  
Queries LCD backlight brightness (via `GET_BRIGHTNESS`).

**Response (JSON):**
```json
{
  "success": true,
  "response": "BRIGHTNESS**100",
  "brightness": 100,
  "error": null
}
```

---

### 18. Supported Languages
**`GET /api/languages`**  
Fetches the list of supported voice/sound firmware languages from the firmware API.

**Response (JSON):**
```json
{
  "success": true,
  "languages": ["English", "Nepali"]
}
```

---

### 19. Language Update URL
**`GET /api/language-update-url`** or **`POST /api/language-update-url`**  
Builds the WebSerial firmware update URL for a specific language and device model.

**Query Parameters / JSON Body:**
- `language`: Target language string (e.g. `"English"`).

**Response (JSON):**
```json
{
  "success": true,
  "url": "https://update.yarsatech.com/pos/?model=B31&port=COM15&lang=English"
}
```

---

### 20. Prepare for Flashing
**`POST /api/prepare-for-flash`**  
Suspends background serial auto-connection for a given duration and releases the serial port so an external tool (like WebSerial) can flash the hardware.

**Body (JSON):**
```json
{
  "duration": 120
}
```
*`duration` is in seconds (default `120`).*

---

## WebSocket (Socket.IO) Communication

The background service uses Socket.IO for real-time status updates and command feedback.

**Connection URL:** `ws://127.0.0.1:9121` or `http://127.0.0.1:9121`

### Authentication

Socket.IO connections require a valid API token provided in the `auth` object during the initial handshake.

**Example (Client-side):**
```javascript
const socket = io("http://127.0.0.1:9121", {
  auth: {
    token: "your-api-key"
  }
});
```

Connections missing the token or using an invalid token will be automatically rejected by the server.

### Client-to-Server Events

#### `send_command`
Dispatches an operational command frame to the device (alternative to the POST `/api/command` endpoint). Enforces the same protocol validation and verb allowlisting (`SAFE_TRANSACTION_VERBS`) with CR/LF rejection before serial dispatch. Administrative verbs (`FORMAT`, `RESET`, `BLE_*`) are strictly blocked.

**Payload:**
```json
{
  "command": "PASS**Rs. 150.00**Payment successful"
}
```

### Server-to-Client Events

#### `device_status`
Emitted immediately upon connection and whenever the device connection state changes.

**Payload:**
```json
{
  "connected": true,
  "port": "COM15",
  "device_id": "NIZIPOSB31",
  "firmware_id": "2.0.0",
  "update_available": false
}
```

#### `command_result`
Emitted after a command sent via `send_command` is processed.

**Payload:**
```json
{
  "command": "IDLE",
  "success": true,
  "error": null
}
```

---

## Error Handling

| Status Code | Description |
| :--- | :--- |
| `200` | OK. Operation completed or data returned. |
| `400` | Bad Request. Missing parameters or invalid data. |
| `401` | Unauthorized. Missing or invalid `X-API-Key`. |
| `403` | Forbidden. Attempted access from non-localhost IP or disallowed origin. |
| `429` | Too Many Requests. Throttled due to excessive failed auth attempts (max 10/min). `Retry-After: 60` enforced. |

---

## Integration

A billing website or POS backend calls `http://127.0.0.1:9121` directly with the `X-API-Key` header. For multi-lane stores, set the same custom key on every checkout machine (**Settings → Set Custom Key**) so the billing system uses one key everywhere.

Supported payment websites need no integration: the Nizi POS Connector browser extension reads the QR and payment status from the page and forwards them to this API.

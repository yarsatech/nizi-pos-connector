# Changelog

All notable changes to the Nizi POS Connector ecosystem (Desktop Application and Chrome Web Extension) are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and security controls are mapped to ISO/IEC 27001:2022, ISO/IEC 25010:2023, and OWASP ASVS v4.0.3 standards.

---

## [2.2.0 / 1.6.0] - 2026-11-16

### Security Remediations (VAPT Audit Baseline)
- **Directory Isolation & Access Control Lists (NIZI-005 / CWE-732 / ISO 27001 A.12.1.2):**
  - Enforced administrative privilege elevation in Windows installer (`PrivilegesRequired=admin`), preventing unprivileged execution or fallback.
  - Locked deployment path strictly to 64-bit Program Files (`C:\Program Files\NiziPOSConnector`).
  - Configured discretionary access control lists (`users-readexec`) across the application directory and runtime binaries, preventing unprivileged standard user accounts or user-space processes from modifying or planting DLLs.
  - Isolated sensitive credential stores (Windows DPAPI keys) and mutable logs to `%LOCALAPPDATA%\Yarsa Tech\Nizi POS Connector`.
- **Diagnostic Attack Surface Elimination & Pre-Serial Protocol Gatekeeping (NIZI-004 / CWE-20 / OWASP ASVS V5):**
  - Excised the interactive "Raw Command" card and JavaScript transmission routine (`sendRaw()`) from the diagnostic dashboard.
  - Enforced synchronous pre-serial validation on `/api/command` and WebSocket connections prior to hardware UART transmission.
  - Rejection of control characters (`\r`, `\n`, `\x00-\x1f`, `\x7f`) with `HTTP 400 Bad Request`.
  - Enforced strict operational verb allowlists (`SAFE_TRANSACTION_VERBS`: `QR`, `WAIT`, `PASS`, `FAIL`, `INFO`, `TEXT`, `WARN`, `IDLE`, `WAKE`), immediately rejecting unmapped verbs (such as audit probe `ZZZTEST`) with `HTTP 400 Bad Request`.
  - Isolated administrative verbs (`FORMAT`, `RESET`, `BLE_CHG_PIN`, `START_RTIMAGE`) from network API invocation.
- **Centralized Session-Bound Payment State Machine & Zero-Fallback Verification (NIZI-009 / CWE-345 / ISO 27001 A.14.1.3):**
  - Implemented centralized active session lifecycle management (`activeSession`) in `NiziPosCore` as the sole authorization gatekeeper for hardware UART commands.
  - Extracted candidate transaction identifiers from EMVCo Tag 62 (subtags 01 and 05), Tag 54 amounts, and Tag 53 currencies upon QR code generation.
  - Completely removed unvalidated substring matching (`indexOf("SUCCESS")`, `indexOf("PAID")`) and loose fallback checks across all payment adapters.
  - Enforced multi-factor session binding requiring active session presence, non-expired TTL (15 minutes), and candidate transaction identifier verification before dispatching payment completion frames.
  - Deterministic hardware display amount binding: display amounts are bound to `activeSession.amount`, preventing reliance on inconsistent completion payloads.
  - Enforced anti-replay terminal locking: the session locks upon reaching `TERMINAL_PAID`, rejecting duplicate or replayed completion frames. A failure (`FAILED`) is retryable and must match the session's transaction identifiers, so a later verified completion is still delivered.
  - Atomic session invalidation: QR replacement immediately clears active session state and resets debounce counters.
- **Site Adapter Settlement Hardening:**
  - Standardized discrete terminal response code extraction across Fonepay (`code === "RES000"` / `status === "SUCCESS"`), NepalPay, Revenue FCGO, and Sutra platforms (`chk-coll-status`), routing structured IDs and amounts to `NiziPosCore`.
- **OTA Update Integrity (ISO 27001 A.8.32 / CWE-494 / CWE-22):**
  - Manifests are accepted only over HTTPS with a 64-hex SHA-256 digest; archives failing verification are deleted from staging.
  - The JSON-RPC `install_ota` method takes no parameters and installs only the update found by the preceding `check_ota`, removing caller-controlled download URLs.
  - The updater backs up the installation, rolls back on failure, retains the backup if rollback fails, and never relaunches the application from an elevated process. Refused elevation exits with code `3` and leaves the installation unchanged.
  - The new version is copied into the installation directory before the swap, and the swap is rename-only. A journal (`.nizi-ota-swap.json`) records each phase; the next updater run restores the previous version after an interrupted swap, discards an interrupted copy, or completes the cleanup after a committed one.
  - OTA archives ship `ota-updater`; the application runs the helper from the verified archive, so each release is installed by its own updater and the installed helper is replaced. Publishing refuses archives without it. Installations upgraded from 2.1.x receive the new helper on their first OTA update after 2.2.0.
- **Local API Hardening (OWASP ASVS V2.2 / V3.4 / V5.1 / V7.4):**
  - Failed-auth throttling is partitioned by caller origin, preventing a hostile page or extension from locking out the native POS integration.
  - The Socket.IO transport enforces the REST CORS allowlist; connection state and command results are sent only to the requesting client.
  - Idle-mode, BLE and flash-preparation parameters are type- and range-validated (HTTP 400); image errors no longer echo exception text; serial frames are bounded to 4096 characters and 8 fields.
  - `Host` header restricted to loopback authorities (DNS-rebinding defence); the dashboard's own loopback origin is permitted in allowlist mode.
  - Socket.IO sessions are revoked when the API key is regenerated or replaced.
  - Failed-auth throttle tables are bounded (LRU) with the origin component truncated, preventing memory exhaustion by rotating `Origin` values.
  - The dashboard loads the Socket.IO client from `static/vendor/` instead of a CDN; the CSP `script-src` no longer admits an external host.
- **OTA Privilege Boundary (CWE-367 / CWE-59 / CWE-732):**
  - The elevated helper verifies a private copy of the archive against the digest pinned by its unelevated parent and refuses to run without one.
  - The elevated helper terminates only the invoking user's processes and opens its log without following symbolic links.
  - The macOS bundle remains `root:wheel` after installation and update; macOS error dialogs pass text as arguments.
  - The updater no longer inherits the JSON-RPC stdio of the headless backend; a failed relaunch is reported to the operator.
- **Logging and Data Handling (ISO 27001 A.8.15):**
  - Serial frames are logged by verb only at INFO; `app.log` rotates at 2 MiB (three generations); the configuration directory is `0700` and the log `0600` on POSIX.
  - Linux package removal no longer deletes users' configuration directories; Arch packages record root ownership.
- **Runtime Resilience (ISO 25010 Reliability):**
  - Global exception hooks keep the tray running after an unexpected error; Settings feedback timers are owned by their widgets.
  - A busy port 9121 is reported to the operator (PyQt6 dialog, SwiftUI feedback) instead of failing silently.
  - Cancelling Quit keeps the tray icon; device disconnects run off the GUI thread and shutdown waits at most 3 seconds.
  - Serial timeout restoration and the auto-connect loop tolerate unplugged devices and driver errors.
  - The headless backend answers malformed JSON-RPC input with an error and tolerates invalid UTF-8.
  - The SwiftUI frontend detects backend termination, fails pending calls, applies per-call timeouts, ignores `SIGPIPE`, and restarts the backend with exponential back-off.
  - `ci.yml` runs with read-only repository permissions.
- **Extension Back-off Availability (ISO 25010 Reliability):**
  - Background polling runs as a single chain; `Retry-After` is capped at 5 minutes; cashier-initiated payment sends bypass the local 401/429 back-off; a successful popup connection test clears the block.
  - Merchant URL matching follows Chrome match-pattern semantics, rejecting look-alike hosts and query-string matches.
- **Extension Settlement Reliability (ISO 25010 Reliability):**
  - PASS frames are retried (2 s, 5 s) while the session is unchanged; re-observing the same QR never re-arms a settled session.
  - Amounts with thousands separators are parsed as the full value; command text fields are stripped of control characters and the `**` delimiter.
  - Revenue FCGO keeps the armed session across the success-page navigation; Sutra receipt polling is bound to its session and capped at 5 minutes.
  - Content scripts orphaned by an extension update report a reload instruction; app requests time out after 8 seconds; several connector tabs are supported.
  - Sutra, Sutrarajaswa and Revenue FCGO receive the page's WebSocket frames from a MAIN-world content script; the former inline script injection was blocked by the Manifest V3 extension CSP, so WebSocket settlements were never observed in Chrome.
  - Fonepay status payloads carrying `status` as a plain string (for example `{"status":"SUCCESS","prn":...}`) are evaluated with their transaction identifier instead of being discarded.
  - Page `WebSocket` and `EventSource` wrappers keep the native constants (`OPEN`, `CLOSED`, ...), which page clients compare `readyState` against.
  - The extension repository verifies the built packages end to end: Chromium (every supported site, App API and serial mode with a simulated CH340 port, popup) and Firefox (popup and payment flows), against simulated merchant pages and a simulated desktop app.

### Added
- UI-agnostic OTA service (`ota/service.py`) shared by the PyQt6 tray and the SwiftUI frontend, with SemVer-correct comparison (`ota/versioning.py`) and repository resolution (`ota/repository.py`).
- Unified release workflow (`.github/workflows/release.yml`) with manual dispatch, digest verification before publish, and pre-release isolation from `/releases/latest`.
- Dynamic OTA repository resolution: `NIZI_POS_CONNECTOR_GITHUB_REPO`, user config, bundled config, then the `origin` remote for source runs. Forks publish updates from their own releases without source changes.
- Custom API keys accept 16–128 characters (`CUSTOM_API_KEY_MIN_LEN` / `CUSTOM_API_KEY_MAX_LEN`), accommodating SHA-512 hex integration keys.
- Confirmation prompt for the PyQt6 Format action, matching the SwiftUI frontend.
- Engineering handoff specification (`docs/OTA_VERSIONING_AND_VAPT_HANDOFF.md`).
- Automated VAPT security verification test suite (`tests/test_vapt_security.py`) covering diagnostic UI element removal, API authentication enforcement, protocol sanitization, administrative verb isolation, and an end-to-end multi-scenario Node.js state machine simulation.
- Packaging and uninstallation integrity test suite (`tests/test_install_uninstall_integrity.py`) validating single-instance mutex handling, administrative installer boundaries, and complete uninstaller deletion directives.
- Dynamic extension packaging pipeline injecting git release tags during build while maintaining repository source files (`manifest.json`, `package.json`) anchored at baseline `0.1.0`.

### Changed
- Windows installer ships `uninstall_windows.ps1`, fixes the install directory (`DisableDirPage=yes`), and scopes `[InstallDelete]` to `{app}\*` so per-user configuration and the protected API key survive upgrades.
- Linux and macOS uninstallers resolve the invoking user's home under `sudo` and remove the package registration (`dpkg`, `rpm`, `pacman`, `pkgutil`).
- Canonical naming: "Nizi POS Connector" for the application, "NiziPOS" for the hardware, `NiziPOSConnector` for binaries.
- PyQt6 and SwiftUI labels aligned (Connect, Restart, Format, Send Status/QR/Text, Screen Type, Settings…).
- The OTA check runs in the background after the tray starts instead of blocking startup.
- Configured `AppMutex=NiziPOSConnectorMutex` and `CloseApplications=yes` in `win_setup.iss` to synchronize with `main.py` mutex and ensure running connector instances are terminated gracefully prior to installation or uninstallation.
- Configured uninstaller directives (`[UninstallDelete]`) to completely remove application binaries, local caches (`%LOCALAPPDATA%`), and roaming credentials (`%APPDATA%`).
- Configured in-place upgrade directives (`[InstallDelete]`) to purge stale files before extracting updated binaries.
- Suppressed compiler warnings (`UsedUserAreasWarning=no`) for intentional per-user credential cleanup routines during uninstallation.

### Removed
- Per-platform release workflows (`windows-release.yml`, `linux-release.yml`, `macos-release.yml`).
- Hard-coded OTA repository in the tracked `config.json`; hard-coded developer path and version in the SwiftUI backend client.
- Dashboard Restart/Format buttons, which the API rejects by design (administrative verbs are not network-callable).
- Ad-hoc `verify_cors.py` and `verify_security.py` scripts, superseded by the unit suite.
- Removed raw command diagnostic dashboard input interface.
- Removed vulnerable global fallback variables and unanchored event listeners in the extension core.
- Removed raw substring matching across payment gateway message brokers.

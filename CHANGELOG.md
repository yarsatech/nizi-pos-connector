# Changelog

Notable changes to Nizi POS Connector (desktop app) and its browser extension. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [2.2.0 / extension 1.6.0] - Unreleased

### Added
- Native SwiftUI app on macOS; redesigned PyQt6 interface on Windows and Linux.
- Custom API keys of 16 to 128 characters for multi-lane setups.
- Single release workflow for Windows, Linux and macOS; CI on all three platforms.
- Windows uninstaller; Linux and macOS uninstall scripts remove the package registration.
- Browser extension: end-to-end tests in Chrome and Firefox; serial mode connects automatically.

### Changed
- Updates install from the verified update archive with that release's own updater. An interrupted update restores the previous version on the next run.
- The update check runs in the background after startup.
- The Windows installer installs to Program Files and keeps user settings and the API key across upgrades.
- The local API accepts only display and status commands; maintenance operations stay in the desktop app.
- The dashboard serves the Socket.IO client locally instead of from a CDN.
- Consistent naming: "Nizi POS Connector" (app), "NiziPOS" (display).
- Browser extension: a payment result is shown only when it matches the displayed QR, exactly once, with retries; status polling backs off without blocking the cashier.

### Fixed
- B32/B33 320x480 image scaling and model detection.
- The tray keeps running after unexpected errors; a busy port 9121 is reported.
- Device disconnects no longer freeze the interface.
- Browser extension: Sutra, Sutrarajaswa and Revenue now receive WebSocket payment confirmations in Chrome; Fonepay no longer ignores simple success replies; amounts with thousands separators are read correctly.
- The tray window no longer crashes when a status message timer fires after the window was rebuilt.
- The local API refuses non-loopback `Host` headers on the Socket.IO transport as well, not only on REST routes.
- The dashboard no longer attempts a WebSocket upgrade that the server cannot serve (HTTP 500 on every connection); it stays on long-polling.
- The dashboard rejects a wrong API key without saving it or closing the key dialog; notifications are styled again.
- The CORS allowlist starts from the defaults in `config.json`. Sites added or removed in Settings (built-in ones included) are stored as changes, so updates keep them and still add newly supported sites; a fresh install restores every default. Previously a saved list replaced the defaults permanently.

### Removed
- Raw command input on the dashboard.
- Per-platform release workflows.

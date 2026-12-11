# Nizi POS Connector

Desktop service that connects a NiziPOS customer display to the cashier's computer. It runs in the system tray (menu bar on macOS) and lets billing software and payment websites show QR codes, payment results and messages on the display.

- **Platforms:** Windows, macOS (native SwiftUI app) and Linux.
- **Local API:** REST and Socket.IO on `http://127.0.0.1:9121`, protected by an API key.
- **Dashboard:** `http://localhost:9121` to connect the device, send screens, upload images and change device settings.
- **Browser extension:** reads QR codes and payment status on supported payment websites and forwards them to the display.
- **Automatic updates:** the app and the device firmware update from GitHub Releases.

## Install

Download the installer for your platform from the [latest release](../../releases/latest): `.exe` (Windows), `.pkg` (macOS), or `.deb` / `.rpm` / `.pkg.tar.zst` (Linux). Then connect the display over USB; the app detects it automatically.

## Use

- Setup, tray menu and dashboard: [User Guide](./docs/USER_GUIDE.md)
- Integrating billing software: [API Documentation](./docs/API_DOCUMENTATION.md) and [`openapi.yaml`](./docs/openapi.yaml)
- Driving the display directly from a web page: [WebSerial Integration](./docs/WEBSERIAL_INTEGRATION.md)

## Develop

```bash
python -m venv venv
pip install -r requirements.txt
python main.py                              # run from source
python -m unittest discover -s tests        # tests
```

Building installers and publishing releases: [Build and Release Guide](./docs/BUILD_GUIDE.md). Changes per version: [CHANGELOG](./CHANGELOG.md).

## Security

See [SECURITY.md](./SECURITY.md).

## License

[MIT](./LICENSE) © Yarsa Tech

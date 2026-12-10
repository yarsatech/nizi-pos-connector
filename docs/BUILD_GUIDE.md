# Nizi POS Connector Build Guide

Compile **Nizi POS Connector** into a standalone executable for Windows, macOS, or Linux. PyInstaller does not cross-compile: build on the OS you target.

## Prerequisites

1. **Python 3.10+**
2. **Virtual environment** (recommended):
   ```bash
   python -m venv venv
   ```
3. **Activate**
   - Windows: `.\venv\Scripts\activate`
   - Linux/macOS: `source venv/bin/activate`
4. **Dependencies**
   ```bash
   pip install -r requirements.txt
   ```

## Distribution metadata

Repo-root **`config.json`** (distribution metadata) holds app name, author, version, main/updater exe names, and OTA folder prefixes. Its `github_repo` is intentionally empty. At build time `build.spec` writes a stamped copy to `build/dist-config/config.json` and bundles that copy:

| Field | Source (first non-empty) |
| :--- | :--- |
| `version` | `NIZI_BUILD_VERSION`, then `config.json`, then `0.0.0` |
| `github_repo` | `NIZI_POS_CONNECTOR_GITHUB_REPO`, then `config.json`, then the `origin` remote |

The release workflow sets both variables, so a fork's builds update from the fork's own releases. This is not the same file as the per-user `config.json` under the OS app data directory.

For **Inno Setup**, keep this **`config.json`** as **single-line JSON** (or ensure the first line contains `"version":"…"`) so the compiler can read `AppVersion`.

## Running Tests

Verify the codebase functionality before packaging:

```bash
# Run all tests using unittest discovery
python -m unittest discover -s tests -v

# Or run specific test modules
python tests/test_device_manager.py
python tests/test_config.py
python tests/test_firmware_api.py
python tests/test_ui_components.py
```

## Build

```bash
pyinstaller build.spec
```

### Output layout

| Platform | Main output |
|----------|-------------|
| **Windows** | `dist/NiziPOSConnector/NiziPOSConnector.exe` (onedir — same folder includes `ota-updater.exe`, `static/`, etc.) |
| **Linux** | `dist/NiziPOSConnector/NiziPOSConnector` |
| **macOS** | `dist/NiziPOSConnector.app` |

## Inno Setup (Windows installer)

After a successful PyInstaller build, execute Inno Setup compilation from the repository root:

```powershell
iscc win_setup.iss
```

The installer packages `dist\NiziPOSConnector\` into `dist\NiziPOSConnector-Installer-<version>-x64.exe`.

### Windows Security & Installation Hardening (ISO 27001 A.12.1.2 / NIZI-005)
- **Target Path:** The installer targets `C:\Program Files\NiziPOSConnector\` (`DefaultDirName={commonpf}\NiziPOSConnector`, `ArchitecturesInstallIn64BitMode=x64compatible`).
- **Administrative Privileges:** Configured with `PrivilegesRequired=admin` and `PrivilegesRequiredOverridesAllowed=none`, suppressing per-user dialogs and enforcing Windows UAC elevation before installation.
- **Access Control Lists (ACLs):** Binary assets and directories are configured with `Permissions: users-readexec`, allowing unprivileged user accounts to execute the service while preventing unauthorized DLL or binary modification.
- **User State Isolation:** Mutable configuration and DPAPI encrypted credentials reside strictly in `%LOCALAPPDATA%\Yarsa Tech\Nizi POS Connector\`.

## macOS Package Installer (.pkg)

Compile the macOS native application bundle, generate ICNS icons, disable bundle relocation, and generate the signed `.pkg` installer:

```bash
chmod +x build_mac.sh
./build_mac.sh dist 1.0.0
```

The output package is created at `dist/NiziPOSConnector-Installer-<version>-macOS.pkg`.

## Linux Unified Packages (.deb, .rpm, .tar.zst)

Package the application across Debian, Red Hat, and Arch Linux distributions:

```bash
chmod +x build_linux.sh
APP_VERSION=1.0.0 ./build_linux.sh all
```

Output packages are emitted to `dist/`.

## Automated CI/CD Release Workflows

`.github/workflows/release.yml` builds all platforms on tag push (`v*`) and on manual dispatch. Manual runs produce `0.0.0-dev.<run>` artifacts without publishing.

| Job | Runner | Function |
| :--- | :--- | :--- |
| `metadata` | `ubuntu-latest` | SemVer validation; pre-release detection |
| `build-windows` | `windows-latest` | Tests, PyInstaller, Inno Setup, OTA archive |
| `build-linux` | `ubuntu-22.04` | Tests, PyInstaller, `.deb`/`.rpm`/pacman, OTA archive |
| `build-macos` | `macos-14` | Tests, SwiftUI frontend, `.pkg`, OTA archive |
| `publish` | `ubuntu-latest` | Digest verification, draft release, upload, publish |

Pre-release tags (for example `v2.3.0-rc.1`) are published as pre-releases and never marked latest, so production clients are not offered them.

Each build job outputs:
1. Native platform installer (`.exe`, `.pkg`, `.deb`/`.rpm`).
2. OTA update archive (`NiziPOSConnector-<platform>-ota-<version>.zip`).
3. SHA-256 verification manifest (`manifest-<platform>.json`).

## Troubleshooting

- **Linux tray**: Install `libappindicator3-1` (or equivalent) if the tray icon is missing.
- **Hooks**: `build.spec` lists common hidden imports (`flask_socketio`, serial, PyQt6, etc.).

# Build and Release Guide

PyInstaller does not cross-compile: build on the operating system you target.

## Setup

```bash
python -m venv venv
# Windows: .\venv\Scripts\activate    Linux/macOS: source venv/bin/activate
pip install -r requirements.txt
git submodule update --init   # browser extension (private repository; optional)
```

## Tests

```bash
python -m unittest discover -s tests
```

On a machine without a display, set `QT_QPA_PLATFORM=offscreen`.

## Distribution metadata

The repository-root `config.json` holds the app name, author, version, executable names and OTA folder prefixes. `build.spec` writes a stamped copy to `build/dist-config/config.json` and bundles it:

| Field | Source (first non-empty) |
| :--- | :--- |
| `version` | `NIZI_BUILD_VERSION`, then `config.json`, then `0.0.0` |
| `github_repo` | `NIZI_POS_CONNECTOR_GITHUB_REPO`, then `config.json`, then the `origin` remote |

The release workflow sets both variables, so every build checks for updates in the repository that published it. The Windows installer takes its version from `/DAppVer`, which the release workflow passes.

`cors_allowed_origins` in `config.json` is the default CORS allowlist: the payment websites allowed out of the box. Edit it there to add or retire a site for every installation; each release ships the current list. Per-user changes made in Settings are stored separately as added and removed sites, so they survive updates and a new default still reaches installations that removed other sites.

## Build

```bash
pyinstaller build.spec
```

| Platform | Output |
| :--- | :--- |
| Windows | `dist/NiziPOSConnector/NiziPOSConnector.exe` (folder also holds `ota-updater.exe` and `static/`) |
| Linux | `dist/NiziPOSConnector/NiziPOSConnector` |
| macOS | `dist/NiziPOSConnector.app` |

### Windows installer

```powershell
iscc win_setup.iss
```

Produces `dist\NiziPOSConnector-Installer-<version>-x64.exe`. The installer requires administrator rights, installs to `C:\Program Files\NiziPOSConnector\` with read/execute-only access for standard users, and keeps per-user settings and the API key in `%LOCALAPPDATA%\Yarsa Tech\Nizi POS Connector\` across upgrades.

### macOS package

```bash
./build_mac.sh dist <version>
```

Produces `dist/NiziPOSConnector-Installer-<version>-macOS.pkg`, including the native SwiftUI frontend.

### Linux packages

```bash
APP_VERSION=<version> ./build_linux.sh all
```

Produces `.deb`, `.rpm` and Arch `.pkg.tar.zst` packages in `dist/`.

## Continuous integration

`.github/workflows/ci.yml` runs the test suite on Windows, Linux and macOS for every push to `main` and every pull request; a newer push to a pull request cancels its older run. The extension is tested by its own repository's CI.

## Releasing

Push a SemVer tag:

```bash
git tag v2.3.0
git push origin v2.3.0
```

`.github/workflows/release.yml` then:

1. Builds and tests Windows, Linux and macOS (`build-windows`, `build-linux`, `build-macos`).
2. Produces each platform's installer, an OTA archive (`NiziPOSConnector-<platform>-ota-<version>.zip`) and an OTA manifest (`manifest-<platform>.json`) holding the archive's SHA-256 digest.
3. Creates a draft GitHub Release, uploads everything, and publishes it only when every platform succeeded.

Installed apps look only at the latest published release, so nothing reaches users until a tag is pushed. Tags with a suffix (`v2.3.0-rc.1`) are published as pre-releases and are never offered as updates. Running the workflow manually builds `0.0.0-dev.<run>` artifacts without publishing.

## Troubleshooting

- **Linux tray icon missing:** install `libappindicator3-1` or your distribution's equivalent.
- **Missing module at runtime:** add it to the hidden imports in `build.spec`.

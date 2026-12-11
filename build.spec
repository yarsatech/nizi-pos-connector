# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec for Nizi POS Connector (main app + OTA helper).
Build with:  pyinstaller build.spec
"""

import json
import os
import re
import sys
import platform

# Identify platform details
is_mac = platform.system() == "Darwin"

base_dir = os.path.dirname(os.path.abspath(SPEC))
sys.path.insert(0, base_dir)
from ota.repository import git_origin_repo, normalize_github_repo  # noqa: E402


def _stamp_dist_config() -> tuple[str, str]:
    """Write the bundled config.json with release metadata; return (path, version).

    Tracked ``config.json`` is never modified. Overrides:
    * ``NIZI_BUILD_VERSION``             — release version (CI: tag without ``v``).
    * ``NIZI_POS_CONNECTOR_GITHUB_REPO`` — OTA repository (CI: ``github.repository``).
    Local builds fall back to ``config.json`` values, then the git ``origin`` remote.
    """
    with open(os.path.join(base_dir, "config.json"), encoding="utf-8") as f:
        meta = json.load(f)
    version = (os.environ.get("NIZI_BUILD_VERSION") or str(meta.get("version") or "")).strip() or "0.0.0"
    repo = normalize_github_repo(
        os.environ.get("NIZI_POS_CONNECTOR_GITHUB_REPO") or meta.get("github_repo")
    ) or git_origin_repo(base_dir) or ""
    if not repo:
        print("WARNING: no GitHub repository resolved; OTA updates are disabled in this build.")
    meta["version"] = version
    meta["github_repo"] = repo
    out_dir = os.path.join(base_dir, "build", "dist-config")
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, "config.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2, ensure_ascii=False)
    print(f"Bundled metadata: version={version} github_repo={repo or '<none>'}")
    return out_path, version


dist_config_path, release_version = _stamp_dist_config()
# CFBundle*Version must be numeric (pre-release suffixes are not allowed).
_numeric = re.match(r"\d+(?:\.\d+)*", release_version)
bundle_version = _numeric.group(0) if _numeric else "0.0.0"
mac_icns = os.path.join(base_dir, "assets", "icon.icns")
exe_icon = mac_icns if (is_mac and os.path.exists(mac_icns)) else os.path.join(base_dir, "assets", "icon.ico")

main_script    = os.path.join(base_dir, "main.py")
updater_script = os.path.join(base_dir, "ota", "ota_updater.py")

# ── Collect every local .py module explicitly ─────────────────────────────
# hiddenimports alone is not sufficient for modules that are imported lazily
# (inside functions / deferred). Listing them here forces PyInstaller's
# analysis engine to walk their bytecode and pull in all transitive deps.
local_modules = [
    os.path.join(base_dir, "ui_app.py"),
    os.path.join(base_dir, "ui_components.py"),
    os.path.join(base_dir, "theme_support.py"),
    os.path.join(base_dir, "tray_app.py"),
    os.path.join(base_dir, "web_server.py"),
    os.path.join(base_dir, "device_manager.py"),
    os.path.join(base_dir, "device_responses.py"),
    os.path.join(base_dir, "config.py"),
    os.path.join(base_dir, "security.py"),
    os.path.join(base_dir, "backend_rpc.py"),
    os.path.join(base_dir, "ota", "update_manager.py"),
    os.path.join(base_dir, "ota", "service.py"),
    os.path.join(base_dir, "ota", "github.py"),
    os.path.join(base_dir, "ota", "versioning.py"),
    os.path.join(base_dir, "ota", "repository.py"),
    os.path.join(base_dir, "ota", "firmware_api.py"),
]

a_main = Analysis(
    [main_script] + local_modules,   # <-- explicit module list fixes the error
    pathex=[base_dir],
    binaries=[],
    datas=[
        (os.path.join(base_dir, 'static'), 'static'),
        (os.path.join(base_dir, 'assets'), 'assets'),
        (dist_config_path, '.'),
    ],
    hiddenimports=[
        'flask',
        'flask_socketio',
        'engineio.async_drivers.threading',
        'engineio.async_drivers.eventlet',
        'eventlet',
        'bidict',
        'engineio',
        'serial',
        'serial.tools',
        'serial.tools.list_ports',
        'PyQt6',
        'PyQt6.QtSvg',
        'PIL',
        'platformdirs',
        'ui_app',
        'ui_components',
        'theme_support',
        'tray_app',
        'web_server',
        'device_manager',
        'device_responses',
        'config',
        'security',
        'backend_rpc',
        'ota',
        'ota.update_manager',
        'ota.service',
        'ota.github',
        'ota.versioning',
        'ota.repository',
        'ota.firmware_api',
        'waitress',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['pystray'],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    noarchive=False,
)

pyz_main = PYZ(a_main.pure, a_main.zipped_data)

exe_main = EXE(
    pyz_main,
    a_main.scripts,
    [],                      # Move binaries/zipfiles/datas to COLLECT for non-onefile macOS bundle
    exclude_binaries=True,   # Required for BUNDLE on macOS sometimes
    name='NiziPOSConnector',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=exe_icon,
)

#
# Updater helper (OTA replacement tool)
#
a_updater = Analysis(
    [updater_script],
    pathex=[base_dir],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['pystray'],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    noarchive=False,
)

pyz_updater = PYZ(a_updater.pure, a_updater.zipped_data)

exe_updater = EXE(
    pyz_updater,
    a_updater.scripts,
    a_updater.binaries,
    a_updater.zipfiles,
    a_updater.datas,
    name="ota-updater",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=exe_icon,
)

coll = COLLECT(
    exe_main,
    exe_updater,
    a_main.binaries,
    a_main.zipfiles,
    a_main.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='NiziPOSConnector',
)

# Added BUNDLE for macOS to create a proper .app and hide terminal
if is_mac:
    app = BUNDLE(
        coll,                # Use collective binaries
        name='NiziPOSConnector.app',
        icon=exe_icon,
        bundle_identifier='com.yarsatech.nizi-pos-connector',
        info_plist={
            'CFBundleName': 'Nizi POS Connector',
            'CFBundleDisplayName': 'Nizi POS Connector',
            'CFBundleShortVersionString': bundle_version,
            'CFBundleVersion': bundle_version,
            'LSUIElement': True,
            'NSHighResolutionCapable': True,
        },
    )

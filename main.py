"""
Nizi POS Connector — entry point.

Starts the Flask web server (background thread) and the system tray UI (main thread).
"""

import logging
import os
import sys

# ── DLL Search Path Lockdown (NIZI-005) ──────────────────────────────────
if os.name == "nt":
    try:
        import ctypes
        # Remove current working directory from DLL search order
        ctypes.windll.kernel32.SetDllDirectoryW("")
        # Restrict DLL loading to System32 and Application directory
        ctypes.windll.kernel32.SetDefaultDllDirectories(0x00000800 | 0x00000200)
    except Exception:
        pass

# ── Logging ──────────────────────────────────────────────────────────────

from config import APP_NAME, APP_VERSION, config

# Ensure log directory exists
log_file = config.config_dir / "app.log"
is_headless = "--headless" in sys.argv
log_handlers = [logging.FileHandler(log_file, encoding="utf-8")]
if not is_headless:
    log_handlers.append(logging.StreamHandler(sys.stdout))
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  %(name)s  %(message)s",
    datefmt="%H:%M:%S",
    handlers=log_handlers,
)
logger = logging.getLogger("nizi_pos_connector")

# ── Resolve paths when running as frozen exe ─────────────────────────────

if getattr(sys, "frozen", False):
    # Running as PyInstaller bundle
    BASE_DIR = sys._MEIPASS
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Ensure Flask can find the static folder
os.chdir(BASE_DIR)


def main():
    # ── Single-Instance check ────────────────────────────────────────────────
    win32_mutex = None
    posix_lock_file = None
    if getattr(sys, "frozen", False) and os.name == "nt":
        import ctypes
        mutex_name = "NiziPOSConnectorMutex"
        win32_mutex = ctypes.windll.kernel32.CreateMutexW(None, False, mutex_name)
        last_error = ctypes.windll.kernel32.GetLastError()
        if last_error == 183:  # ERROR_ALREADY_EXISTS
            logger.warning("Another instance of Nizi POS Connector is already running. Exiting.")
            sys.exit(0)
    elif getattr(sys, "frozen", False) and os.name != "nt":
        import fcntl
        lock_name = "backend.lock" if "--headless" in sys.argv else "app.lock"
        lock_path = config.config_dir / lock_name
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        posix_lock_file = open(lock_path, "w", encoding="utf-8")
        try:
            fcntl.flock(posix_lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            posix_lock_file.write(str(os.getpid()))
            posix_lock_file.flush()
        except BlockingIOError:
            logger.warning("Another instance of Nizi POS Connector is already running. Exiting.")
            sys.exit(0)

    logger.info("═" * 50)
    logger.info("  %s starting …", APP_NAME)
    logger.info("═" * 50)

    if "--headless" in sys.argv:
        from backend_rpc import run_headless_rpc
        sys.exit(run_headless_rpc())

    # Create the PyQt6 Application
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtGui import QIcon
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    # Set global application icon
    icon_path = os.path.join(BASE_DIR, "assets", "icon.ico")
    if os.path.exists(icon_path):
        app.setWindowIcon(QIcon(icon_path))

    from web_server import start_server_thread, get_device_manager
    from tray_app import TrayApp

    # Start web server in a background thread
    try:
        server_thread = start_server_thread()
        logger.info(f"Web server thread started -> http://{config.server_host}:{config.server_port}")
    except Exception as e:
        logger.error(f"Failed to start web server: {e}")
        # On macOS bundle failure, we might want to alert the user or just keep the tray running

    # Get the shared device manager from the web server module
    device = get_device_manager()

    # Start auto-connect polling
    device.start_auto_connect()

    # Now that we have the device manager, wire quit handler properly.
    def on_quit():
        from ui_components import ModernPromptDialog

        dlg = ModernPromptDialog(
            parent=None,
            title="Exit",
            headline_text="Exit Nizi POS Connector",
            info_text="Disconnect device and stop local service.",
            yes_text="Exit",
            no_text="Cancel",
        )
        dlg.exec()
        
        if dlg.is_accepted:
            logger.info("Shutting down …")
            device.disconnect()
            os._exit(0)  # Ensure all threads are terminated immediately

    # Create the floating PyQt UI
    from ui_app import TrayFlyout
    ui = TrayFlyout(device_manager=device, web_port=config.server_port, on_quit=on_quit)

    # Run system tray on the main thread
    tray = TrayApp(device_manager=device, ui_app=ui, on_quit=on_quit)

    # ── OTA update check (background; prompts when a newer release exists) ──
    update_manager = None
    if getattr(sys, "frozen", False):
        from ota.service import OtaService
        from ota.update_manager import UpdateManager

        def on_update_launched():
            logger.info("OTA helper launched; exiting so it can replace installed files.")
            device.disconnect()
            os._exit(0)

        update_manager = UpdateManager(
            OtaService(
                github_repo=config.github_repo,
                current_version=APP_VERSION,
                config_dir=config.config_dir,
            )
        )
        update_manager.check_in_background(on_launched=on_update_launched)
    else:
        logger.info("Running from source; skipping OTA update check.")

    # Run UI on main thread (required by Qt)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()

"""
Nizi POS Connector — system tray icon and menu (connect / dashboard / quit).
"""

import logging
import os
from PyQt6.QtWidgets import QSystemTrayIcon, QMenu
from PyQt6.QtGui import QIcon, QAction
from PyQt6.QtCore import QObject, pyqtSignal, pyqtSlot
from PIL import Image, ImageDraw
import io

from config import APP_NAME

logger = logging.getLogger(__name__)

ICON_SIZE = 64


def _create_qicon(connected: bool) -> QIcon:
    """Generate a simple colored icon: green if connected, gray if not, as a QIcon."""
    img = Image.new("RGBA", (ICON_SIZE, ICON_SIZE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Background circle
    bg_color = (16, 185, 129, 255) if connected else (100, 116, 139, 255)
    draw.ellipse([4, 4, ICON_SIZE - 4, ICON_SIZE - 4], fill=bg_color)

    # Inner "N" letter approximation using lines
    inner_color = (255, 255, 255, 255)
    m = 18  # margin
    # N shape: left bar, diagonal, right bar
    draw.line([(m, ICON_SIZE - m), (m, m)], fill=inner_color, width=4)
    draw.line([(m, m), (ICON_SIZE - m, ICON_SIZE - m)], fill=inner_color, width=4)
    draw.line([(ICON_SIZE - m, ICON_SIZE - m), (ICON_SIZE - m, m)], fill=inner_color, width=4)

    # Convert PIL Image to QIcon via bytes
    byte_array = io.BytesIO()
    img.save(byte_array, format="PNG")
    from PyQt6.QtGui import QPixmap
    pixmap = QPixmap()
    pixmap.loadFromData(byte_array.getvalue())
    return QIcon(pixmap)


class TrayApp(QObject):
    """System tray shell for the background connector service (PyQt6)."""
    status_changed_signal = pyqtSignal(bool, str)

    def __init__(self, device_manager, ui_app=None, on_quit=None):
        super().__init__()
        self._device = device_manager
        self._ui_app = ui_app
        self._on_quit = on_quit
        self._connected = bool(device_manager.connected)
        self._stopped = False
        self._icon_cache: dict[bool, QIcon] = {}
        self._rendered_state: bool | None = None

        # Initialize QSystemTrayIcon
        self._tray_icon = QSystemTrayIcon(self)
        self._update_icon()
        self._tray_icon.setContextMenu(self._build_menu())
        
        # Connect activation signal (e.g. double click)
        self._tray_icon.activated.connect(self._on_tray_activated)
        
        self._tray_icon.show()

        # Connect status change signal to run on main thread
        self.status_changed_signal.connect(self._on_status_changed_main_thread)

        # Listen for device status changes
        original_callback = device_manager._on_status_change

        def _status_wrapper(connected, port):
            if not self._stopped:
                self.status_changed_signal.emit(bool(connected), port or "")
            if original_callback:
                original_callback(connected, port)

        device_manager.set_status_callback(_status_wrapper)

    @pyqtSlot(bool, str)
    def _on_status_changed_main_thread(self, connected: bool, port: str):
        if self._stopped:
            return
        self._connected = bool(connected)
        self._update_icon()

    def _build_tray_icon(self, connected: bool) -> QIcon:
        cached = self._icon_cache.get(connected)
        if cached is not None:
            return cached

        from ui_components import _resolve_asset_path
        icon_path = _resolve_asset_path("icon.ico")
        if os.path.exists(icon_path):
            try:
                img = Image.open(icon_path)
                if not connected:
                    if img.mode != "RGBA":
                        img = img.convert("RGBA")
                    _, _, _, a = img.split()
                    gray = img.convert("L")
                    img = Image.merge("RGBA", (gray, gray, gray, a))
                byte_array = io.BytesIO()
                img.save(byte_array, format="PNG")
                from PyQt6.QtGui import QPixmap
                pixmap = QPixmap()
                pixmap.loadFromData(byte_array.getvalue())
                icon = QIcon(pixmap)
                self._icon_cache[connected] = icon
                return icon
            except Exception as e:
                logger.error(f"Failed to process tray icon: {e}")

        fallback = _create_qicon(connected)
        self._icon_cache[connected] = fallback
        return fallback

    def _update_icon(self):
        """Update the tray icon image to reflect connection state."""
        if self._stopped or self._rendered_state is self._connected:
            return
        self._rendered_state = self._connected
        self._tray_icon.setIcon(self._build_tray_icon(self._connected))
        tip = f"{APP_NAME} — Connected" if self._connected else f"{APP_NAME} — Disconnected"
        self._tray_icon.setToolTip(tip)

    def _on_tray_activated(self, reason):
        """Handle tray icon click."""
        import platform
        if platform.system() == "Darwin":
            # On macOS, left-click natively triggers the context menu.
            # Doing it manually here causes duplicate overlapping menus.
            return
            
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self._on_toggle_ui()

    def _on_connect(self):
        """Menu: Connect device (auto-detect)."""
        import threading
        def _do():
            result = self._device.connect()
            if result["success"]:
                logger.info(f"Tray: connected on {result['port']}")
            else:
                logger.warning(f"Tray: connect failed — {result['error']}")
        threading.Thread(target=_do, daemon=True).start()

    def _on_disconnect(self):
        """Menu: Disconnect device (off the GUI thread: it waits for any transfer in progress)."""
        import threading
        threading.Thread(target=self._device.disconnect, daemon=True, name="tray-disconnect").start()

    def _on_toggle_ui(self):
        """Menu: Show the native popup UI."""
        if self._ui_app:
            self._ui_app.toggle()

    def _on_settings(self):
        """Menu: Show Settings dialog."""
        from ui_components import SettingsDialog
        dlg = SettingsDialog()
        dlg.exec()

    def _on_exit(self):
        """Menu: Quit the application."""
        logger.info("Tray: quit requested")
        if self._on_quit:
            # Exits the process when confirmed; returning means the operator cancelled.
            self._on_quit()
            logger.info("Tray: quit cancelled")
            return
        self._stopped = True
        self._tray_icon.hide()

    def _build_menu(self):
        menu = QMenu()
        
        show_action = QAction("Show Menu", self)
        show_action.triggered.connect(self._on_toggle_ui)
        show_action.setCheckable(False)
        menu.addAction(show_action)

        settings_action = QAction("Settings...", self)
        settings_action.triggered.connect(self._on_settings)
        menu.addAction(settings_action)

        menu.addSeparator()

        connect_action = QAction("Connect Device", self)
        connect_action.triggered.connect(self._on_connect)
        menu.addAction(connect_action)
        
        disconnect_action = QAction("Disconnect", self)
        disconnect_action.triggered.connect(self._on_disconnect)
        menu.addAction(disconnect_action)
        
        menu.addSeparator()
        
        quit_action = QAction(f"Quit {APP_NAME}", self)
        quit_action.triggered.connect(self._on_exit)
        menu.addAction(quit_action)
        
        return menu

    def stop(self):
        """Stop the tray icon programmatically."""
        self._stopped = True
        self._tray_icon.hide()

"""
Nizi POS Connector — SwiftUI / Apple HIG-inspired floating PyQt6 control panel.
"""

import logging
import os
import platform
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Iterable

from PyQt6.QtCore import (
    QEasingCurve,
    QEvent,
    QPropertyAnimation,
    QSize,
    Qt,
    QTimer,
    QUrl,
    pyqtSignal,
    pyqtSlot,
)
from PyQt6.QtGui import QDesktopServices, QGuiApplication, QIcon, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from config import APP_NAME, APP_VERSION
from device_manager import (
    SCREEN_PROFILES,
    get_device_capabilities,
    resolve_screen_dimensions,
)
from device_responses import collect_device_settings, prepare_device_jpeg
from ota.firmware_api import build_update_url, extract_model_code, get_languages
from theme_support import get_flyout_stylesheet, get_theme_tokens, prefers_light_theme
from ui_components import (
    CenteredPushButton,
    CompactItemDelegate,
    InsetGroupedCard,
    ModernPromptDialog,
    SwiftSegmentedControl,
    SwiftTabBar,
    _resolve_asset_path,
    make_hairline_divider,
    make_section_header,
    tint_icon,
)

logger = logging.getLogger(__name__)


def _ms_to_seconds(value, default_s: int) -> int:
    """Convert a device-reported millisecond string to seconds; malformed values use *default_s*."""
    try:
        return int(str(value).strip()) // 1000
    except (TypeError, ValueError):
        return default_s


def _get_icon(name: str, color_hex: str | None = None, size: int = 16) -> QIcon:
    """Resolve and return a monochrome tinted QIcon for a Material SVG asset."""
    filename = f"icons/{name}.svg" if not name.endswith(".svg") else f"icons/{name}"
    if color_hex is None:
        color_hex = get_theme_tokens(prefers_light_theme())["text_secondary"]
    return tint_icon(filename, color_hex=str(color_hex), size=size)


class SafeComboBox(QComboBox):
    """Scroll-safe QComboBox with ClickFocus only and clean popup focus reset."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        view = QListView()
        view.setUniformItemSizes(True)
        self.setView(view)
        self.setItemDelegate(CompactItemDelegate(28, self))
        self.activated.connect(lambda _: self.clearFocus())

    def hidePopup(self):
        super().hidePopup()
        self.clearFocus()

    def wheelEvent(self, event):
        if self.view() and self.view().isVisible():
            super().wheelEvent(event)
        else:
            event.ignore()


class SafeSlider(QSlider):
    """Scroll-safe QSlider that ignores accidental wheel adjustments."""

    def __init__(self, orientation=Qt.Orientation.Horizontal, parent=None):
        super().__init__(orientation, parent)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)

    def wheelEvent(self, event):
        event.ignore()


class TrayFlyout(QWidget):
    status_updated = pyqtSignal(bool, str)
    upload_status_updated = pyqtSignal(str, str, bool)
    wallpaper_upload_status_updated = pyqtSignal(str, str, bool)
    wallpaper_progress_updated = pyqtSignal(int)
    toggle_visibility = pyqtSignal()
    languages_loaded = pyqtSignal(list)
    # (on_done callback, controls to re-enable, result) delivered from the device worker.
    device_task_finished = pyqtSignal(object, object, object)

    def __init__(self, device_manager, web_port=9121, on_quit=None):
        super().__init__()
        self.device = device_manager
        self.web_port = web_port
        self.on_quit_callback = on_quit
        # Single worker thread: every serial round-trip leaves the Qt event loop and
        # requests reach the device in submission order.
        self._device_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="nizi-ui-device")

        self.setWindowTitle(APP_NAME)
        self.setObjectName("mainWindow")
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setMinimumWidth(420)
        self.setMaximumWidth(450)

        screen_height = QGuiApplication.primaryScreen().availableGeometry().height()
        self.setMaximumHeight(int(screen_height * 0.90))

        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.WindowCloseButtonHint
            | Qt.WindowType.MSWindowsFixedSizeDialogHint
        )
        self.setWindowFlag(Qt.WindowType.WindowMinimizeButtonHint, False)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, False)

        _base = Path(__file__).resolve().parent
        _arrow = (_base / "assets" / "dropdown_arrow.svg").as_posix()
        app = QApplication.instance()
        palette_lightness = app.palette().window().color().lightness() if app is not None else None
        self._light_theme = prefers_light_theme(palette_lightness=palette_lightness)
        self.theme_tokens = get_theme_tokens(self._light_theme)
        self.setStyleSheet(get_flyout_stylesheet(self._light_theme, _arrow))

        self.status_updated.connect(self._on_status_updated)
        self.upload_status_updated.connect(self._on_upload_status)
        self.wallpaper_upload_status_updated.connect(self._on_wallpaper_upload_status)
        self.wallpaper_progress_updated.connect(self._on_wallpaper_upload_progress)
        self.toggle_visibility.connect(self._toggle_internal)
        self.languages_loaded.connect(self._on_languages_loaded)
        self.device_task_finished.connect(self._on_device_task_finished)

        icon_path = _resolve_asset_path("icon.ico")
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))

        self._page_anim: QPropertyAnimation | None = None
        self._disposed = False
        self._build_ui()
        self._is_visible = False

        original_callback = self.device._on_status_change

        def _on_status_wrapper(connected, port):
            self.status_updated.emit(connected, port or "")
            if original_callback:
                original_callback(connected, port)

        self.device.set_status_callback(_on_status_wrapper)
        self._on_status_updated(self.device.connected, self.device.port or "")

        threading.Thread(target=self._fetch_languages, daemon=True).start()

    # ── UI Construction ──────────────────────────────────────────────────

    def _build_ui(self):
        c = self.theme_tokens
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # ── Pinned Header ────────────────────────────────────────────────
        self.header_widget = QWidget()
        header_outer = QVBoxLayout(self.header_widget)
        header_outer.setContentsMargins(16, 10, 16, 6)
        header_outer.setSpacing(0)

        header_layout = QHBoxLayout()
        header_layout.setSpacing(10)

        app_badge = QLabel()
        app_badge.setFixedSize(28, 28)
        app_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        app_badge.setStyleSheet("background-color: transparent; border: none;")
        ico_path = _resolve_asset_path("icon.ico")
        if os.path.exists(ico_path):
            pm = QIcon(ico_path).pixmap(QSize(56, 56))
            if not pm.isNull():
                pm = pm.scaled(
                    56,
                    56,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                pm.setDevicePixelRatio(2)
                app_badge.setPixmap(pm)
        header_layout.addWidget(app_badge, 0, Qt.AlignmentFlag.AlignVCenter)

        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(1)

        title = QLabel("Nizi POS Connector")
        title.setObjectName("headerTitle")
        title_col.addWidget(title)

        subtitle = QLabel(f"127.0.0.1:{self.web_port}")
        subtitle.setObjectName("headerSubtitle")
        title_col.addWidget(subtitle)

        header_layout.addLayout(title_col)
        header_layout.addStretch()

        version_lbl = QLabel(f"v{APP_VERSION}")
        version_lbl.setObjectName("versionLabel")
        header_layout.addWidget(version_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_theme_toggle = CenteredPushButton()
        self.btn_theme_toggle.setObjectName("themeToggleBtn")
        self.btn_theme_toggle.setFixedSize(28, 24)
        self.btn_theme_toggle.setIconSize(QSize(14, 14))
        self.btn_theme_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_theme_toggle.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_theme_toggle.clicked.connect(self._toggle_theme)
        self._update_theme_toggle_icon()
        header_layout.addWidget(self.btn_theme_toggle, 0, Qt.AlignmentFlag.AlignVCenter)

        header_outer.addLayout(header_layout)
        main_layout.addWidget(self.header_widget)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        scroll_content = QWidget()
        scroll_content.setObjectName("scrollContent")
        self.scroll_content = scroll_content

        root = QVBoxLayout(scroll_content)
        root.setContentsMargins(16, 2, 16, 10)
        root.setSpacing(8)

        scroll.setWidget(scroll_content)
        main_layout.addWidget(scroll, 1)

        # ── Connection Status Card ───────────────────────────────────────
        card = InsetGroupedCard(object_name="statusCard")
        card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(14, 10, 14, 10)
        card_layout.setSpacing(8)

        # Top row: Status dot + info + Connect/Disconnect button
        conn_top = QHBoxLayout()
        conn_top.setSpacing(10)

        self.status_dot = QLabel()
        self.status_dot.setFixedSize(10, 10)

        status_text_col = QVBoxLayout()
        status_text_col.setContentsMargins(0, 0, 0, 0)
        status_text_col.setSpacing(2)

        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.setSpacing(7)
        status_row.addWidget(self.status_dot, 0, Qt.AlignmentFlag.AlignVCenter)

        self.status_label = QLabel("Disconnected")
        self.status_label.setObjectName("statusLabel")
        status_row.addWidget(self.status_label)
        status_row.addStretch()
        status_text_col.addLayout(status_row)

        self.instruction_label = QLabel("Plug in device to get started.")
        self.instruction_label.setObjectName("instructionLabel")
        status_text_col.addWidget(self.instruction_label)

        self.firmware_label = QLabel("")
        self.firmware_label.setObjectName("instructionLabel")
        self.firmware_label.setVisible(False)
        status_text_col.addWidget(self.firmware_label)

        conn_top.addLayout(status_text_col, 1)

        self.btn_action = CenteredPushButton("Connect")
        self.btn_action.setIcon(_get_icon("link", "#ffffff", size=16))
        self.btn_action.setIconSize(QSize(16, 16))
        self.btn_action.setObjectName("connectBtn")
        self.btn_action.setFixedHeight(32)
        self.btn_action.setMinimumWidth(118)
        self.btn_action.clicked.connect(self._manual_connect)
        conn_top.addWidget(self.btn_action, 0, Qt.AlignmentFlag.AlignVCenter)

        card_layout.addLayout(conn_top)

        # Firmware update inline hairline row (flat, no nested warning box)
        self.update_banner = QFrame()
        self.update_banner.setObjectName("updateBanner")
        banner_outer = QVBoxLayout(self.update_banner)
        banner_outer.setContentsMargins(0, 0, 0, 0)
        banner_outer.setSpacing(6)
        banner_outer.addWidget(make_hairline_divider())

        banner_layout = QHBoxLayout()
        banner_layout.setContentsMargins(0, 0, 0, 0)
        banner_layout.setSpacing(8)

        self.update_available_label = QLabel("Update available")
        self.update_available_label.setStyleSheet(
            f"color: {c['warning_text']}; font-size: 8.5pt; font-weight: 600; background: transparent;"
        )
        banner_layout.addWidget(self.update_available_label, 1)

        self.btn_update_firmware = CenteredPushButton("Update Device Firmware")
        self.btn_update_firmware.setIcon(_get_icon("download", str(c["text_primary"]), size=14))
        self.btn_update_firmware.setIconSize(QSize(14, 14))
        self.btn_update_firmware.setObjectName("secondaryBtn")
        self.btn_update_firmware.setFixedHeight(28)
        self.btn_update_firmware.clicked.connect(self._open_firmware_update_page)
        banner_layout.addWidget(self.btn_update_firmware)
        banner_outer.addLayout(banner_layout)

        self.update_banner.setVisible(False)
        self.update_available_label.setVisible(False)
        self.btn_update_firmware.setVisible(False)
        card_layout.addWidget(self.update_banner)

        card_layout.addWidget(make_hairline_divider())

        # Mode Selection Row (Segmented Control + synced hidden radios)
        self.mode_container = QHBoxLayout()
        self.mode_container.setSpacing(10)

        mode_lbl = QLabel("Auto-Connect")
        mode_lbl.setObjectName("modeLabel")
        self.mode_container.addWidget(mode_lbl)
        self.mode_container.addStretch()

        self.mode_segmented = SwiftSegmentedControl(["Auto", "Manual"])
        self.mode_segmented.set_theme(self._light_theme)
        self.mode_segmented.setFixedWidth(156)
        self.mode_segmented.currentIndexChanged.connect(self._on_mode_segmented_changed)
        self.mode_container.addWidget(self.mode_segmented)

        card_layout.addLayout(self.mode_container)

        # Port selection area (visible only in Manual + Disconnected)
        self.port_selection_container = QWidget()
        port_layout = QVBoxLayout(self.port_selection_container)
        port_layout.setContentsMargins(0, 2, 0, 0)
        port_layout.setSpacing(6)
        port_layout.addWidget(make_hairline_divider())

        port_header = QHBoxLayout()
        port_header.addWidget(self._make_field_label("Serial Port"))
        port_header.addStretch()

        self.btn_rescan = CenteredPushButton("Rescan")
        self.btn_rescan.setIcon(_get_icon("refresh", str(c["text_secondary"]), size=14))
        self.btn_rescan.setIconSize(QSize(14, 14))
        self.btn_rescan.setObjectName("ghostBtn")
        self.btn_rescan.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_rescan.clicked.connect(self._rescan_ports)
        port_header.addWidget(self.btn_rescan)
        port_layout.addLayout(port_header)

        self.port_dropdown = SafeComboBox()
        self.port_dropdown.setPlaceholderText("Select a port…")
        port_layout.addWidget(self.port_dropdown)

        card_layout.addWidget(self.port_selection_container)
        root.addWidget(card)

        # ── Control Panel ────────────────────────────────────────────────
        self.commands_container = QWidget()
        self.commands_container.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        commands_layout = QVBoxLayout(self.commands_container)
        commands_layout.setContentsMargins(0, 0, 0, 0)
        commands_layout.setSpacing(10)

        commands_layout.addWidget(make_section_header("Control Panel"))

        self.page_selector = SwiftTabBar(
            [
                ("Quick Actions", "Quick", "light_mode"),
                ("Device Config", "Config", "settings"),
                ("Upload Images", "Images", "folder_open"),
                ("Status Screen", "Status", "info"),
                ("QR Display", "QR", "qr_code_2"),
                ("Text Display", "Text", "send"),
                ("Idle Mode", "Idle", "bedtime"),
            ]
        )
        self.page_selector.set_theme(self._light_theme)
        self.page_selector.currentIndexChanged.connect(self._switch_page)
        commands_layout.addWidget(self.page_selector)

        self.stack = QStackedWidget()
        self.stack.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        commands_layout.addWidget(self.stack)

        self._build_page_quick()          # 0
        self._build_page_device_config()  # 1
        self._build_page_upload_images()  # 2
        self._build_page_status()         # 3
        self._build_page_qr()             # 4
        self._build_page_text()           # 5
        self._build_page_idle_mode()      # 6
        self.page_selector.setCurrentIndex(0)
        self._switch_page(0, animate=False)

        root.addWidget(self.commands_container)
        root.addStretch(1)

        # ── Pinned Footer Utility Bar ────────────────────────────────────
        self.footer_widget = QWidget()
        footer_outer = QVBoxLayout(self.footer_widget)
        footer_outer.setContentsMargins(16, 0, 16, 10)
        footer_outer.setSpacing(6)
        footer_outer.addWidget(make_hairline_divider())

        footer_layout = QHBoxLayout()
        footer_layout.setContentsMargins(0, 0, 0, 0)

        self.btn_settings = CenteredPushButton("Settings…")
        self.btn_settings.setIcon(_get_icon("settings", str(c["text_muted"]), size=14))
        self.btn_settings.setIconSize(QSize(14, 14))
        self.btn_settings.setObjectName("ghostBtn")
        self.btn_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_settings.clicked.connect(self._open_settings)
        footer_layout.addWidget(self.btn_settings)

        footer_layout.addStretch()

        self.btn_quit = CenteredPushButton("Quit")
        self.btn_quit.setIcon(_get_icon("logout", str(c["text_muted"]), size=14))
        self.btn_quit.setIconSize(QSize(14, 14))
        self.btn_quit.setObjectName("ghostBtn")
        self.btn_quit.clicked.connect(self._quit_app)
        footer_layout.addWidget(self.btn_quit)

        footer_outer.addLayout(footer_layout)
        main_layout.addWidget(self.footer_widget)

        for btn in self.findChildren(QPushButton):
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            if not btn.icon().isNull() and btn not in (self.btn_settings, self.btn_quit, self.btn_rescan, self.btn_theme_toggle) and not btn.objectName().startswith("tab") and btn.parent() is not self.page_selector:
                btn.setIconSize(QSize(16, 16))

        scroll_content.installEventFilter(self)
        card.installEventFilter(self)
        self.commands_container.installEventFilter(self)

    # ── Page Builders ────────────────────────────────────────────────────

    def _make_field_label(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("fieldLabel")
        return lbl

    def _build_page_status(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        card = InsetGroupedCard()
        cl = QVBoxLayout(card)
        cl.setContentsMargins(14, 12, 14, 14)
        cl.setSpacing(8)

        cl.addWidget(self._make_field_label("Screen Type"))
        self.status_type = SafeComboBox()
        self.status_type.addItems([
            "INFO — Information",
            "PASS — Payment Successful",
            "WAIT — Please Wait",
            "FAIL — Payment Failed",
            "WARN — Warning",
        ])
        self.status_type.currentTextChanged.connect(self._on_status_type_change)
        cl.addWidget(self.status_type)

        cl.addWidget(self._make_field_label("Title / Amount"))
        self.status_field1 = QLineEdit("Important")
        cl.addWidget(self.status_field1)

        cl.addWidget(self._make_field_label("Message"))
        self.status_field2 = QLineEdit("Keep device connected")
        cl.addWidget(self.status_field2)

        self._on_status_type_change(self.status_type.currentText())

        cl.addSpacing(4)
        self.btn_send_status = CenteredPushButton("Send Status")
        self.btn_send_status.setIcon(_get_icon("send", "#ffffff"))
        self.btn_send_status.setObjectName("primaryBtn")
        self.btn_send_status.setFixedHeight(34)
        self.btn_send_status.clicked.connect(self._send_status)
        cl.addWidget(self.btn_send_status)

        self.status_feedback = QLabel("")
        self.status_feedback.setObjectName("instructionLabel")
        self.status_feedback.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_feedback.setVisible(False)
        cl.addWidget(self.status_feedback)

        layout.addWidget(card)
        self.stack.addWidget(page)

    def _build_page_qr(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        card = InsetGroupedCard()
        cl = QVBoxLayout(card)
        cl.setContentsMargins(14, 10, 14, 12)
        cl.setSpacing(6)

        cl.addWidget(self._make_field_label("Amount"))
        self.qr_amount = QLineEdit("Rs. 123.45")
        cl.addWidget(self.qr_amount)

        cl.addWidget(self._make_field_label("Scan Text"))
        self.qr_scan_text = QLineEdit("SCAN TO PAY")
        cl.addWidget(self.qr_scan_text)

        cl.addWidget(self._make_field_label("QR Payload"))
        self.qr_payload = QTextEdit()
        self.qr_payload.setPlaceholderText("Paste QR payload data here…")
        self.qr_payload.setMaximumHeight(54)
        cl.addWidget(self.qr_payload)

        cl.addSpacing(4)
        self.btn_send_qr = CenteredPushButton("Send QR")
        self.btn_send_qr.setIcon(_get_icon("send", "#ffffff"))
        self.btn_send_qr.setObjectName("primaryBtn")
        self.btn_send_qr.setFixedHeight(34)
        self.btn_send_qr.clicked.connect(self._send_qr)
        cl.addWidget(self.btn_send_qr)

        self.qr_feedback = QLabel("")
        self.qr_feedback.setObjectName("instructionLabel")
        self.qr_feedback.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_feedback.setVisible(False)
        cl.addWidget(self.qr_feedback)

        layout.addWidget(card)
        self.stack.addWidget(page)

    def _build_page_text(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        card = InsetGroupedCard()
        cl = QVBoxLayout(card)
        cl.setContentsMargins(14, 10, 14, 12)
        cl.setSpacing(6)

        cl.addWidget(self._make_field_label("Title"))
        self.text_title = QLineEdit("Main Title")
        cl.addWidget(self.text_title)

        cl.addWidget(self._make_field_label("Subtitle"))
        self.text_subtitle = QLineEdit("Subtitle")
        cl.addWidget(self.text_subtitle)

        cl.addWidget(self._make_field_label("Message"))
        self.text_msg = QTextEdit()
        self.text_msg.setPlainText("Message body")
        self.text_msg.setMaximumHeight(54)
        cl.addWidget(self.text_msg)

        cl.addSpacing(4)
        self.btn_send_text = CenteredPushButton("Send Text")
        self.btn_send_text.setIcon(_get_icon("send", "#ffffff"))
        self.btn_send_text.setObjectName("primaryBtn")
        self.btn_send_text.setFixedHeight(34)
        self.btn_send_text.clicked.connect(self._send_text)
        cl.addWidget(self.btn_send_text)

        self.text_feedback = QLabel("")
        self.text_feedback.setObjectName("instructionLabel")
        self.text_feedback.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.text_feedback.setVisible(False)
        cl.addWidget(self.text_feedback)

        layout.addWidget(card)
        self.stack.addWidget(page)

    def _build_page_upload_images(self):
        c = self.theme_tokens
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # Section 1: Persistent Wallpaper
        wall_card = InsetGroupedCard(object_name="statusCard")
        wall_card_layout = QVBoxLayout(wall_card)
        wall_card_layout.setContentsMargins(12, 10, 12, 10)
        wall_card_layout.setSpacing(6)

        wall_title = QLabel("Wallpaper")
        wall_title.setStyleSheet(f"font-weight: 600; color: {c['text_primary']}; font-size: 9.5pt;")
        self._wall_title = wall_title
        wall_card_layout.addWidget(wall_title)

        self.wallpaper_file_path = None

        wall_opts_grid = QGridLayout()
        wall_opts_grid.setContentsMargins(0, 0, 0, 0)
        wall_opts_grid.setHorizontalSpacing(8)
        wall_opts_grid.setVerticalSpacing(2)

        wall_opts_grid.addWidget(self._make_field_label("Wallpaper Slot"), 0, 0)
        wall_opts_grid.addWidget(self._make_field_label("Screen Size"), 0, 1)

        self.wallpaper_slot = SafeComboBox()
        self.wallpaper_slot.addItems(["IMG1 — Primary", "IMG2 — Secondary"])
        wall_opts_grid.addWidget(self.wallpaper_slot, 1, 0)

        self.wallpaper_size = SafeComboBox()
        self.wallpaper_size.addItems([p["label"] for p in SCREEN_PROFILES])
        wall_opts_grid.addWidget(self.wallpaper_size, 1, 1)
        wall_opts_grid.setColumnStretch(0, 1)
        wall_opts_grid.setColumnStretch(1, 1)
        wall_card_layout.addLayout(wall_opts_grid)

        wall_picker_row = QHBoxLayout()
        wall_picker_row.setContentsMargins(0, 2, 0, 2)
        wall_picker_row.setSpacing(10)

        self.wallpaper_preview = QLabel("No Image")
        self.wallpaper_preview.setObjectName("imagePreview")
        self.wallpaper_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.wallpaper_preview.setFixedSize(68, 56)
        wall_picker_row.addWidget(self.wallpaper_preview)

        wall_picker_col = QVBoxLayout()
        wall_picker_col.setContentsMargins(0, 0, 0, 0)
        wall_picker_col.setSpacing(4)
        wall_picker_col.addStretch()

        self.wallpaper_label = QLabel("No wallpaper selected")
        self.wallpaper_label.setObjectName("instructionLabel")
        self.wallpaper_label.setWordWrap(True)
        wall_picker_col.addWidget(self.wallpaper_label)

        self.btn_select_wallpaper = CenteredPushButton("Browse Wallpaper…")
        self.btn_select_wallpaper.setIcon(_get_icon("folder_open", str(c["text_primary"])))
        self.btn_select_wallpaper.setObjectName("secondaryBtn")
        self.btn_select_wallpaper.setFixedHeight(32)
        self.btn_select_wallpaper.clicked.connect(self._select_wallpaper)
        wall_picker_col.addWidget(self.btn_select_wallpaper)
        wall_picker_col.addStretch()

        wall_picker_row.addLayout(wall_picker_col, 1)
        wall_card_layout.addLayout(wall_picker_row)

        self.btn_upload_wallpaper = CenteredPushButton("Save Wallpaper to Device")
        self.btn_upload_wallpaper.setIcon(_get_icon("download", "#ffffff"))
        self.btn_upload_wallpaper.setObjectName("primaryBtn")
        self.btn_upload_wallpaper.setFixedHeight(34)
        self.btn_upload_wallpaper.clicked.connect(self._upload_wallpaper)
        self.btn_upload_wallpaper.setEnabled(False)
        wall_card_layout.addWidget(self.btn_upload_wallpaper)

        self.wallpaper_feedback = QLabel("")
        self.wallpaper_feedback.setObjectName("instructionLabel")
        self.wallpaper_feedback.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.wallpaper_feedback.setVisible(False)
        wall_card_layout.addWidget(self.wallpaper_feedback)

        layout.addWidget(wall_card)

        # Section 2: Preview Image
        temp_card = InsetGroupedCard(object_name="statusCard")
        temp_card_layout = QVBoxLayout(temp_card)
        temp_card_layout.setContentsMargins(12, 10, 12, 10)
        temp_card_layout.setSpacing(6)

        temp_title = QLabel("Preview Image")
        temp_title.setStyleSheet(f"font-weight: 600; color: {c['text_primary']}; font-size: 9.5pt;")
        self._temp_title = temp_title
        temp_card_layout.addWidget(temp_title)

        self.preview_file_path = None

        temp_picker_row = QHBoxLayout()
        temp_picker_row.setContentsMargins(0, 2, 0, 2)
        temp_picker_row.setSpacing(10)

        self.preview_image_preview = QLabel("No Image")
        self.preview_image_preview.setObjectName("imagePreview")
        self.preview_image_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_image_preview.setFixedSize(68, 56)
        temp_picker_row.addWidget(self.preview_image_preview)

        temp_picker_col = QVBoxLayout()
        temp_picker_col.setContentsMargins(0, 0, 0, 0)
        temp_picker_col.setSpacing(4)
        temp_picker_col.addStretch()

        self.preview_label = QLabel("No preview image selected")
        self.preview_label.setObjectName("instructionLabel")
        self.preview_label.setWordWrap(True)
        temp_picker_col.addWidget(self.preview_label)

        self.btn_select_preview = CenteredPushButton("Browse Preview Image…")
        self.btn_select_preview.setIcon(_get_icon("folder_open", str(c["text_primary"])))
        self.btn_select_preview.setObjectName("secondaryBtn")
        self.btn_select_preview.setFixedHeight(32)
        self.btn_select_preview.clicked.connect(self._select_preview_image)
        temp_picker_col.addWidget(self.btn_select_preview)
        temp_picker_col.addStretch()

        temp_picker_row.addLayout(temp_picker_col, 1)
        temp_card_layout.addLayout(temp_picker_row)

        temp_card_layout.addWidget(self._make_field_label("Screen Size"))
        self.preview_size = SafeComboBox()
        self.preview_size.addItems([p["label"] for p in SCREEN_PROFILES])
        temp_card_layout.addWidget(self.preview_size)

        self.btn_upload_preview = CenteredPushButton("Show Preview on Device")
        self.btn_upload_preview.setIcon(_get_icon("send", "#ffffff"))
        self.btn_upload_preview.setObjectName("primaryBtn")
        self.btn_upload_preview.setFixedHeight(34)
        self.btn_upload_preview.clicked.connect(self._upload_preview_image)
        self.btn_upload_preview.setEnabled(False)
        temp_card_layout.addWidget(self.btn_upload_preview)

        self.preview_feedback = QLabel("")
        self.preview_feedback.setObjectName("instructionLabel")
        self.preview_feedback.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_feedback.setVisible(False)
        temp_card_layout.addWidget(self.preview_feedback)

        layout.addWidget(temp_card)
        self.stack.addWidget(page)

    def _build_page_idle_mode(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        card = InsetGroupedCard()
        cl = QVBoxLayout(card)
        cl.setContentsMargins(14, 12, 14, 14)
        cl.setSpacing(8)

        cl.addWidget(self._make_field_label("Idle Mode"))
        self.idle_mode_dropdown = SafeComboBox()
        self.idle_mode_dropdown.addItems([
            "SLEEP_WAKE — Sleep/Wake Cycle (Default)",
            "SINGLE — Static Image",
            "CYCLE — Alternate Two Images",
            "SLEEP — Sleep After Inactivity",
        ])
        self.idle_mode_dropdown.currentIndexChanged.connect(self._on_idle_mode_change)
        cl.addWidget(self.idle_mode_dropdown)

        self.idle_fields_container = QWidget()
        self.idle_fields_layout = QVBoxLayout(self.idle_fields_container)
        self.idle_fields_layout.setContentsMargins(0, 2, 0, 0)
        self.idle_fields_layout.setSpacing(6)

        self.idle_img1_label = self._make_field_label("Image Name")
        self.idle_img1 = SafeComboBox()
        self.idle_img1.addItems(["IMG1", "IMG2"])
        self.idle_fields_layout.addWidget(self.idle_img1_label)
        self.idle_fields_layout.addWidget(self.idle_img1)

        sleep_wake_row = QHBoxLayout()
        sleep_wake_row.setContentsMargins(0, 0, 0, 0)
        sleep_wake_row.setSpacing(8)

        sleep_col = QVBoxLayout()
        sleep_col.setContentsMargins(0, 0, 0, 0)
        sleep_col.setSpacing(2)
        self.idle_sleep_sec_label = self._make_field_label("Sleep (s) [Min: 30]")
        self.idle_sleep_sec = QLineEdit("30")
        sleep_col.addWidget(self.idle_sleep_sec_label)
        sleep_col.addWidget(self.idle_sleep_sec)
        sleep_wake_row.addLayout(sleep_col, 1)

        wake_col = QVBoxLayout()
        wake_col.setContentsMargins(0, 0, 0, 0)
        wake_col.setSpacing(2)
        self.idle_wake_sec_label = self._make_field_label("Wake (s)")
        self.idle_wake_sec = QLineEdit("120")
        wake_col.addWidget(self.idle_wake_sec_label)
        wake_col.addWidget(self.idle_wake_sec)
        sleep_wake_row.addLayout(wake_col, 1)

        self.idle_fields_layout.addLayout(sleep_wake_row)

        self.idle_img2_label = self._make_field_label("Image 2 Name")
        self.idle_img2 = SafeComboBox()
        self.idle_img2.addItems(["IMG1", "IMG2"])
        self.idle_img2.setCurrentIndex(1)
        self.idle_fields_layout.addWidget(self.idle_img2_label)
        self.idle_fields_layout.addWidget(self.idle_img2)

        cycle_row = QHBoxLayout()
        cycle_row.setContentsMargins(0, 0, 0, 0)
        cycle_row.setSpacing(8)

        t1_col = QVBoxLayout()
        t1_col.setContentsMargins(0, 0, 0, 0)
        t1_col.setSpacing(2)
        self.idle_time1_sec_label = self._make_field_label("Image 1 (s)")
        self.idle_time1_sec = QLineEdit("60")
        t1_col.addWidget(self.idle_time1_sec_label)
        t1_col.addWidget(self.idle_time1_sec)
        cycle_row.addLayout(t1_col, 1)

        t2_col = QVBoxLayout()
        t2_col.setContentsMargins(0, 0, 0, 0)
        t2_col.setSpacing(2)
        self.idle_time2_sec_label = self._make_field_label("Image 2 (s)")
        self.idle_time2_sec = QLineEdit("60")
        t2_col.addWidget(self.idle_time2_sec_label)
        t2_col.addWidget(self.idle_time2_sec)
        cycle_row.addLayout(t2_col, 1)

        self.idle_fields_layout.addLayout(cycle_row)

        cl.addWidget(self.idle_fields_container)

        cl.addSpacing(4)
        self.btn_set_idle = CenteredPushButton("Set Idle Mode")
        self.btn_set_idle.setIcon(_get_icon("bedtime", "#ffffff"))
        self.btn_set_idle.setObjectName("primaryBtn")
        self.btn_set_idle.setFixedHeight(34)
        self.btn_set_idle.clicked.connect(self._send_idle_mode)
        cl.addWidget(self.btn_set_idle)

        self.idle_mode_feedback = QLabel("")
        self.idle_mode_feedback.setObjectName("instructionLabel")
        self.idle_mode_feedback.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.idle_mode_feedback.setVisible(False)
        cl.addWidget(self.idle_mode_feedback)

        layout.addWidget(card)
        self._on_idle_mode_change(0)
        self.stack.addWidget(page)

    def _build_page_device_config(self):
        c = self.theme_tokens
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        # ── Audio & Display Card ─────────────────────────────────────────
        audio_card = InsetGroupedCard()
        al = QVBoxLayout(audio_card)
        al.setContentsMargins(14, 12, 14, 12)
        al.setSpacing(8)

        vol_header = QHBoxLayout()
        vol_header.addWidget(self._make_field_label("Volume"))
        vol_header.addStretch()
        self.volume_val_label = QLabel("80%")
        self.volume_val_label.setObjectName("valueBadge")
        vol_header.addWidget(self.volume_val_label)
        al.addLayout(vol_header)

        self.volume_slider = SafeSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(80)
        self.volume_slider.valueChanged.connect(lambda v: self.volume_val_label.setText(f"{v}%"))
        self.volume_slider.sliderReleased.connect(self._send_volume)
        al.addWidget(self.volume_slider)

        self.volume_feedback = QLabel("")
        self.volume_feedback.setObjectName("instructionLabel")
        self.volume_feedback.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.volume_feedback.setVisible(False)
        al.addWidget(self.volume_feedback)

        al.addWidget(make_hairline_divider())

        bright_header = QHBoxLayout()
        bright_header.addWidget(self._make_field_label("Brightness"))
        bright_header.addStretch()
        self.brightness_val_label = QLabel("80%")
        self.brightness_val_label.setObjectName("valueBadge")
        bright_header.addWidget(self.brightness_val_label)
        al.addLayout(bright_header)

        self.brightness_slider = SafeSlider(Qt.Orientation.Horizontal)
        self.brightness_slider.setRange(0, 100)
        self.brightness_slider.setValue(80)
        self.brightness_slider.valueChanged.connect(lambda v: self.brightness_val_label.setText(f"{v}%"))
        self.brightness_slider.sliderReleased.connect(self._send_brightness)
        al.addWidget(self.brightness_slider)

        self.brightness_feedback = QLabel("")
        self.brightness_feedback.setObjectName("instructionLabel")
        self.brightness_feedback.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.brightness_feedback.setVisible(False)
        al.addWidget(self.brightness_feedback)

        layout.addWidget(audio_card)

        # ── Timeouts Card ────────────────────────────────────────────────
        to_card = InsetGroupedCard()
        tl = QVBoxLayout(to_card)
        tl.setContentsMargins(14, 12, 14, 12)
        tl.setSpacing(8)

        tl.addWidget(self._make_field_label("QR Screen Timeout (seconds)"))
        self.timeout_qr = QLineEdit("300")
        tl.addWidget(self.timeout_qr)

        tl.addWidget(self._make_field_label("Pass/Fail Screen Timeout (seconds)"))
        self.timeout_pf = QLineEdit("20")
        tl.addWidget(self.timeout_pf)

        self.btn_set_timeout = CenteredPushButton("Set Timeouts")
        self.btn_set_timeout.setIcon(_get_icon("hourglass_top", "#ffffff"))
        self.btn_set_timeout.setObjectName("primaryBtn")
        self.btn_set_timeout.setFixedHeight(34)
        self.btn_set_timeout.clicked.connect(self._send_timeout)
        tl.addWidget(self.btn_set_timeout)

        self.timeout_feedback = QLabel("")
        self.timeout_feedback.setObjectName("instructionLabel")
        self.timeout_feedback.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.timeout_feedback.setVisible(False)
        tl.addWidget(self.timeout_feedback)

        layout.addWidget(to_card)

        # ── Bluetooth Card ───────────────────────────────────────────────
        ble_card = InsetGroupedCard()
        bl = QVBoxLayout(ble_card)
        bl.setContentsMargins(14, 12, 14, 12)
        bl.setSpacing(10)

        ble_header_row = QHBoxLayout()
        ble_header_row.setSpacing(8)
        self.ble_icon_lbl = QLabel()
        self.ble_icon_lbl.setFixedSize(16, 16)
        ble_header_row.addWidget(self.ble_icon_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        self.ble_title_lbl = QLabel("Bluetooth")
        self.ble_title_lbl.setObjectName("modeLabel")
        ble_header_row.addWidget(self.ble_title_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        ble_header_row.addStretch()

        self.ble_segmented = SwiftSegmentedControl(["Off", "On"])
        self.ble_segmented.set_theme(self._light_theme)
        self.ble_segmented.setFixedWidth(120)
        self.ble_segmented.currentIndexChanged.connect(self._on_ble_segmented_changed)
        ble_header_row.addWidget(self.ble_segmented, 0, Qt.AlignmentFlag.AlignVCenter)
        bl.addLayout(ble_header_row)

        bl.addWidget(make_hairline_divider())

        ble_pin_row = QHBoxLayout()
        ble_pin_row.setSpacing(8)
        self.btn_ble_change_pin = CenteredPushButton("Change PIN")
        self.btn_ble_change_pin.setIcon(_get_icon("key", str(c["text_primary"])))
        self.btn_ble_change_pin.setIconSize(QSize(16, 16))
        self.btn_ble_change_pin.setObjectName("secondaryBtn")
        self.btn_ble_change_pin.setFixedHeight(32)
        self.btn_ble_change_pin.clicked.connect(self._show_change_pin_dialog)
        ble_pin_row.addWidget(self.btn_ble_change_pin)

        self.btn_ble_reset_pin = CenteredPushButton("Reset PIN")
        self.btn_ble_reset_pin.setIcon(_get_icon("lock_reset", str(c["text_primary"])))
        self.btn_ble_reset_pin.setIconSize(QSize(16, 16))
        self.btn_ble_reset_pin.setObjectName("secondaryBtn")
        self.btn_ble_reset_pin.setFixedHeight(32)
        self.btn_ble_reset_pin.clicked.connect(self._confirm_reset_pin)
        ble_pin_row.addWidget(self.btn_ble_reset_pin)
        bl.addLayout(ble_pin_row)

        self._update_ble_buttons_style(False)

        self.ble_feedback = QLabel("")
        self.ble_feedback.setObjectName("instructionLabel")
        self.ble_feedback.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.ble_feedback.setVisible(False)
        bl.addWidget(self.ble_feedback)

        layout.addWidget(ble_card)

        # ── Language Firmware Card ───────────────────────────────────────
        lang_card = InsetGroupedCard()
        ll = QVBoxLayout(lang_card)
        ll.setContentsMargins(14, 12, 14, 12)
        ll.setSpacing(8)

        ll.addWidget(self._make_field_label("Language Firmware Update"))
        self.language_dropdown = SafeComboBox()
        self.language_dropdown.addItem("Loading languages…")
        self.language_dropdown.setEnabled(False)
        ll.addWidget(self.language_dropdown)

        self.btn_update_language = CenteredPushButton("Download Language Firmware")
        self.btn_update_language.setIcon(_get_icon("download", str(c["text_primary"])))
        self.btn_update_language.setObjectName("secondaryBtn")
        self.btn_update_language.setFixedHeight(32)
        self.btn_update_language.clicked.connect(self._open_language_update_page)
        self.btn_update_language.setEnabled(False)
        ll.addWidget(self.btn_update_language)

        layout.addWidget(lang_card)

        # ── Buzzer Card (B30/B32 only) ───────────────────────────────────
        self.buzzer_container = InsetGroupedCard()
        buzzer_inner = QVBoxLayout(self.buzzer_container)
        buzzer_inner.setContentsMargins(14, 12, 14, 12)
        buzzer_inner.setSpacing(8)

        self.buzzer_section_label = self._make_field_label("Buzzer (B30/B32 only)")
        buzzer_inner.addWidget(self.buzzer_section_label)

        buzzer_row = QHBoxLayout()
        buzzer_row.setSpacing(8)
        self.btn_buzzer_on = CenteredPushButton("Enable")
        self.btn_buzzer_on.setIcon(_get_icon("notifications", str(c["text_primary"])))
        self.btn_buzzer_on.setObjectName("secondaryBtn")
        self.btn_buzzer_on.setFixedHeight(32)
        self.btn_buzzer_on.clicked.connect(self._send_buzzer_on)
        buzzer_row.addWidget(self.btn_buzzer_on)

        self.btn_buzzer_off = CenteredPushButton("Disable")
        self.btn_buzzer_off.setIcon(_get_icon("notifications_off", str(c["text_primary"])))
        self.btn_buzzer_off.setObjectName("secondaryBtn")
        self.btn_buzzer_off.setFixedHeight(32)
        self.btn_buzzer_off.clicked.connect(self._send_buzzer_off)
        buzzer_row.addWidget(self.btn_buzzer_off)
        buzzer_inner.addLayout(buzzer_row)

        self.buzzer_feedback = QLabel("")
        self.buzzer_feedback.setObjectName("instructionLabel")
        self.buzzer_feedback.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.buzzer_feedback.setVisible(False)
        buzzer_inner.addWidget(self.buzzer_feedback)

        layout.addWidget(self.buzzer_container)

        # ── Application Logs Card ────────────────────────────────────────
        logs_card = InsetGroupedCard()
        log_l = QVBoxLayout(logs_card)
        log_l.setContentsMargins(14, 12, 14, 12)
        log_l.setSpacing(8)

        log_l.addWidget(self._make_field_label("Application Logs"))

        log_btn_row = QHBoxLayout()
        log_btn_row.setSpacing(8)
        self.btn_open_log = CenteredPushButton("Open Log File")
        self.btn_open_log.setIcon(_get_icon("folder_open", str(c["text_primary"])))
        self.btn_open_log.setObjectName("secondaryBtn")
        self.btn_open_log.setFixedHeight(32)
        self.btn_open_log.clicked.connect(self._open_log_file)
        log_btn_row.addWidget(self.btn_open_log)

        self.btn_refresh_log = CenteredPushButton("Refresh Logs")
        self.btn_refresh_log.setIcon(_get_icon("refresh", str(c["text_primary"])))
        self.btn_refresh_log.setObjectName("secondaryBtn")
        self.btn_refresh_log.setFixedHeight(32)
        self.btn_refresh_log.clicked.connect(self._refresh_logs)
        log_btn_row.addWidget(self.btn_refresh_log)
        log_l.addLayout(log_btn_row)

        self.log_display = QTextEdit()
        self.log_display.setObjectName("logDisplay")
        self.log_display.setReadOnly(True)
        self.log_display.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.log_display.setMinimumHeight(110)
        log_l.addWidget(self.log_display)

        layout.addWidget(logs_card)
        self.stack.addWidget(page)

    def _build_page_quick(self):
        c = self.theme_tokens
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        # Display & Payment Actions Card
        actions_card = InsetGroupedCard()
        al = QVBoxLayout(actions_card)
        al.setContentsMargins(12, 12, 12, 12)
        al.setSpacing(8)

        grid = QGridLayout()
        grid.setSpacing(8)

        self.btn_idle = CenteredPushButton("IDLE")
        self.btn_idle.setIcon(_get_icon("bedtime", str(c["text_secondary"])))
        self.btn_idle.setObjectName("secondaryBtn")
        self.btn_idle.setFixedHeight(34)
        self.btn_idle.clicked.connect(self._quick_send_idle)
        grid.addWidget(self.btn_idle, 0, 0)

        self.btn_wake = CenteredPushButton("WAKE")
        self.btn_wake.setIcon(_get_icon("light_mode", str(c["text_secondary"])))
        self.btn_wake.setObjectName("secondaryBtn")
        self.btn_wake.setFixedHeight(34)
        self.btn_wake.clicked.connect(self._quick_send_wake)
        grid.addWidget(self.btn_wake, 0, 1)

        self.btn_quick_wait = CenteredPushButton("WAIT")
        self.btn_quick_wait.setIcon(_get_icon("hourglass_top", str(c["text_secondary"])))
        self.btn_quick_wait.setObjectName("secondaryBtn")
        self.btn_quick_wait.setFixedHeight(34)
        self.btn_quick_wait.clicked.connect(self._quick_send_wait)
        grid.addWidget(self.btn_quick_wait, 1, 0)

        self.btn_quick_pass = CenteredPushButton("PASS")
        self.btn_quick_pass.setIcon(_get_icon("check_circle", str(c["text_secondary"])))
        self.btn_quick_pass.setObjectName("secondaryBtn")
        self.btn_quick_pass.setFixedHeight(34)
        self.btn_quick_pass.clicked.connect(self._quick_send_pass)
        grid.addWidget(self.btn_quick_pass, 1, 1)

        al.addLayout(grid)

        self.btn_quick_qr = CenteredPushButton("Send QR")
        self.btn_quick_qr.setIcon(_get_icon("qr_code_2", "#ffffff"))
        self.btn_quick_qr.setObjectName("primaryBtn")
        self.btn_quick_qr.setFixedHeight(36)
        self.btn_quick_qr.clicked.connect(self._send_qr)
        al.addWidget(self.btn_quick_qr)

        layout.addWidget(actions_card)

        # Maintenance Card
        maint_card = InsetGroupedCard()
        ml = QVBoxLayout(maint_card)
        ml.setContentsMargins(12, 10, 12, 12)
        ml.setSpacing(8)

        maint_lbl = QLabel("Maintenance")
        maint_lbl.setStyleSheet(f"color: {c['text_muted']}; font-size: 8.5pt; font-weight: 600;")
        ml.addWidget(maint_lbl)

        row3 = QHBoxLayout()
        row3.setSpacing(8)
        self.btn_restart = CenteredPushButton("Restart")
        self.btn_restart.setIcon(_get_icon("restart_alt", str(c["text_secondary"])))
        self.btn_restart.setObjectName("secondaryBtn")
        self.btn_restart.setFixedHeight(34)
        self.btn_restart.clicked.connect(self._quick_send_restart)
        row3.addWidget(self.btn_restart)

        self.btn_format = CenteredPushButton("Format")
        self.btn_format.setIcon(_get_icon("delete_forever", str(c["danger_text"])))
        self.btn_format.setObjectName("dangerBtn")
        self.btn_format.setFixedHeight(34)
        self.btn_format.clicked.connect(self._quick_send_format)
        row3.addWidget(self.btn_format)
        ml.addLayout(row3)

        layout.addWidget(maint_card)

        self.quick_feedback = QLabel("")
        self.quick_feedback.setObjectName("instructionLabel")
        self.quick_feedback.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.quick_feedback.setVisible(False)
        layout.addWidget(self.quick_feedback)

        self.stack.addWidget(page)

    # ── Page switching ───────────────────────────────────────────────────

    def _switch_page(self, index: int, animate: bool = True):
        for i in range(self.stack.count()):
            self.stack.widget(i).setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        target = self.stack.widget(index)
        target.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        self.stack.setCurrentIndex(index)
        self.stack.updateGeometry()

        if animate and self.isVisible():
            eff = target.graphicsEffect()
            if not isinstance(eff, QGraphicsOpacityEffect):
                eff = QGraphicsOpacityEffect(target)
                target.setGraphicsEffect(eff)
            anim = QPropertyAnimation(eff, b"opacity", self)
            anim.setDuration(170)
            anim.setStartValue(0.35)
            anim.setEndValue(1.0)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.finished.connect(lambda w=target: w.setGraphicsEffect(None) if not getattr(self, "_disposed", False) else None)
            self._page_anim = anim
            anim.start()
        else:
            target.setGraphicsEffect(None)

        QApplication.processEvents()
        self._adjust_window_size()
        self._clear_all_focus()

    # ── Command logic ────────────────────────────────────────────────────

    def _on_status_type_change(self, choice):
        if "PASS" in choice:
            self.status_field1.setText("SUCCESS!")
            self.status_field2.setText("Payment successful")
        elif "WAIT" in choice:
            self.status_field1.setText("Rs. 560.50")
            self.status_field2.setText("Please wait...")  # device payload: ASCII only
        elif "FAIL" in choice:
            self.status_field1.setText("Rs. 560.50")
            self.status_field2.setText("Payment Failed")
        elif "WARN" in choice:
            self.status_field1.setText("Device Not Ready")
            self.status_field2.setText("Please wait")
        elif "INFO" in choice:
            self.status_field1.setText("Important")
            self.status_field2.setText("Keep device connected")

    # ── Device worker ────────────────────────────────────────────────────

    def _run_device_task(
        self,
        work: Callable[[], object],
        on_done: Callable[[object], None] | None = None,
        controls: Iterable[QWidget | None] = (),
    ) -> Future | None:
        """Run *work* on the device worker thread and hand its result to *on_done* on the GUI thread.

        Every widget in *controls* stays disabled until the result is delivered, so a
        request cannot be resubmitted while it is in flight. An exception raised by
        *work* is logged and delivered as ``{"success": False, "error": str(exc)}``.
        """
        if getattr(self, "_disposed", False):
            return None
        held = tuple(w for w in controls if w is not None)
        for widget in held:
            widget.setEnabled(False)

        def _job():
            try:
                result = work()
            except Exception as exc:
                logger.exception("Device task failed")
                result = {"success": False, "response": None, "error": str(exc)}
            if getattr(self, "_disposed", False):
                return
            try:
                self.device_task_finished.emit(on_done, held, result)
            except RuntimeError:
                pass  # flyout already deleted

        try:
            return self._device_executor.submit(_job)
        except RuntimeError:  # executor shut down during teardown
            for widget in held:
                widget.setEnabled(True)
            return None

    @pyqtSlot(object, object, object)
    def _on_device_task_finished(self, on_done, controls, result):
        if getattr(self, "_disposed", False):
            return
        for widget in controls:
            widget.setEnabled(True)
        if on_done is not None:
            on_done(result)

    def _send_device_command(self, work: Callable[[], dict], feedback_label: QLabel, success_text: str, control=None):
        """Run a device call off the GUI thread and report its outcome on *feedback_label*."""
        self._run_device_task(
            work,
            lambda res: self._handle_command_result(res, feedback_label, success_text),
            controls=(control,),
        )

    def _status_frame(self) -> str:
        cmd = self.status_type.currentText().split()[0]
        return f"{cmd}**{self.status_field1.text()}**{self.status_field2.text()}"

    def _send_status(self):
        frame = self._status_frame()
        self._send_device_command(
            lambda: self.device.send_command(frame), self.status_feedback, "Status screen sent", self.btn_send_status
        )

    def _quick_send_wait(self):
        index = self.status_type.findText("WAIT", Qt.MatchFlag.MatchContains)
        if index >= 0:
            self.status_type.setCurrentIndex(index)
        frame = self._status_frame()
        self._send_device_command(
            lambda: self.device.send_command(frame), self.quick_feedback, "Wait screen sent", self.btn_quick_wait
        )

    def _quick_send_pass(self):
        index = self.status_type.findText("PASS", Qt.MatchFlag.MatchContains)
        if index >= 0:
            self.status_type.setCurrentIndex(index)
        frame = self._status_frame()
        self._send_device_command(
            lambda: self.device.send_command(frame), self.quick_feedback, "Pass screen sent", self.btn_quick_pass
        )

    def _quick_send_idle(self):
        self._send_device_command(
            lambda: self.device.send_command("IDLE"), self.quick_feedback, "Device set to IDLE", self.btn_idle
        )

    def _quick_send_wake(self):
        self._send_device_command(
            lambda: self.device.send_command("WAKE"), self.quick_feedback, "Device woken up", self.btn_wake
        )

    def _quick_send_restart(self):
        self._send_device_command(
            lambda: self.device.send_command("RESET"), self.quick_feedback, "Device restarting…", self.btn_restart
        )

    def _quick_send_format(self):
        prompt = ModernPromptDialog(
            parent=self,
            title="Format Device Flash",
            headline_text="Format Device Flash",
            info_text="Erase stored images and reset flash storage?",
            yes_text="Format Device",
            no_text="Cancel",
        )
        prompt.exec()
        accepted = prompt.is_accepted
        prompt.deleteLater()
        if not accepted:
            return
        self._send_device_command(
            lambda: self.device.send_command("FORMAT"), self.quick_feedback, "Format command sent", self.btn_format
        )

    def _send_qr(self):
        frame = (
            f"QR**{self.qr_amount.text()}**{self.qr_scan_text.text()}"
            f"**{self.qr_payload.toPlainText().strip()}"
        )
        if self.sender() == self.btn_quick_qr:
            feedback, control = self.quick_feedback, self.btn_quick_qr
        else:
            feedback, control = self.qr_feedback, self.btn_send_qr
        self._send_device_command(lambda: self.device.send_command(frame), feedback, "QR screen sent", control)

    def _send_text(self):
        frame = (
            f"TEXT**{self.text_title.text()}**{self.text_subtitle.text()}"
            f"**{self.text_msg.toPlainText().strip()}"
        )
        self._send_device_command(
            lambda: self.device.send_command(frame), self.text_feedback, "Text screen sent", self.btn_send_text
        )

    def _open_centered_image_dialog(self, title: str) -> str:
        """Open the OS file picker and center its dialog window on Windows over this panel."""
        if os.name == "nt":
            target_center = self.frameGeometry().center()

            def _center_native_modal():
                try:
                    import ctypes
                    import ctypes.wintypes as wt

                    u32 = ctypes.windll.user32
                    hwnd = u32.GetForegroundWindow()
                    if not hwnd:
                        return
                    pid = wt.DWORD()
                    u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    if pid.value != os.getpid() or hwnd == int(self.winId()):
                        return
                    rect = wt.RECT()
                    if u32.GetWindowRect(hwnd, ctypes.byref(rect)):
                        dw = rect.right - rect.left
                        dh = rect.bottom - rect.top
                        screen = QGuiApplication.screenAt(target_center) or QGuiApplication.primaryScreen()
                        avail = screen.availableGeometry() if screen else None
                        nx = target_center.x() - dw // 2
                        ny = target_center.y() - dh // 2
                        if avail is not None:
                            nx = max(avail.left() + 8, min(nx, avail.right() - dw - 8))
                            ny = max(avail.top() + 8, min(ny, avail.bottom() - dh - 8))
                        u32.SetWindowPos(hwnd, 0, nx, ny, 0, 0, 0x0001 | 0x0004)
                except Exception:
                    pass

            QTimer.singleShot(45, _center_native_modal)

        path, _ = QFileDialog.getOpenFileName(self, title, "", "Images (*.jpg *.jpeg *.png)")
        return path

    def _select_preview_image(self):
        path = self._open_centered_image_dialog("Select Preview Image")
        if path:
            self.preview_file_path = path
            self.preview_label.setText(os.path.basename(path))
            self.preview_label.setStyleSheet(f"color: {self.theme_tokens['text_secondary']};")

            pixmap = QPixmap(path)
            if not pixmap.isNull():
                self.preview_image_preview.setPixmap(
                    pixmap.scaled(
                        self.preview_image_preview.width() - 4,
                        self.preview_image_preview.height() - 4,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )

            if self.device.connected:
                self.btn_upload_preview.setEnabled(True)

    @staticmethod
    def _resolve_upload_dimensions(combo) -> tuple[int, int]:
        """Resolve target pixel dimensions (width, height) from a screen-size selector."""
        size_text = combo.currentText() if hasattr(combo, "currentText") else str(combo or "")
        fallback_index = combo.currentIndex() if hasattr(combo, "currentIndex") else 0
        return resolve_screen_dimensions(size_text, fallback_index=fallback_index)

    def _upload_preview_image(self):
        if not self.preview_file_path:
            return
        self.btn_upload_preview.setEnabled(False)
        self.btn_upload_preview.setText("Uploading…")

        width, height = self._resolve_upload_dimensions(self.preview_size)

        def _work():
            try:
                jpeg_data = prepare_device_jpeg(self.preview_file_path, width, height)
                res = self.device.upload_image(jpeg_data)
                if res.get("success"):
                    self.upload_status_updated.emit("Preview loaded on device", str(self.theme_tokens["success_text"]), True)
                else:
                    self.upload_status_updated.emit(f"Error: {res.get('error', '?')}", str(self.theme_tokens["danger_text"]), True)
            except Exception as e:
                logger.error(f"Preview image error: {e}")
                self.upload_status_updated.emit("Processing error", str(self.theme_tokens["danger_text"]), True)

        threading.Thread(target=_work, daemon=True).start()

    def _select_wallpaper(self):
        path = self._open_centered_image_dialog("Select Wallpaper Image")
        if path:
            self.wallpaper_file_path = path
            self.wallpaper_label.setText(os.path.basename(path))
            self.wallpaper_label.setStyleSheet(f"color: {self.theme_tokens['text_secondary']};")

            pixmap = QPixmap(path)
            if not pixmap.isNull():
                self.wallpaper_preview.setPixmap(
                    pixmap.scaled(
                        self.wallpaper_preview.width() - 4,
                        self.wallpaper_preview.height() - 4,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )

            if self.device.connected:
                self.btn_upload_wallpaper.setEnabled(True)

    def _upload_wallpaper(self):
        if not self.wallpaper_file_path:
            return
        self.btn_upload_wallpaper.setEnabled(False)
        self.btn_upload_wallpaper.setText("Uploading… 0%")

        width, height = self._resolve_upload_dimensions(self.wallpaper_size)
        slot2 = self.wallpaper_slot.currentIndex() == 1

        def _work():
            try:
                jpeg_data = prepare_device_jpeg(self.wallpaper_file_path, width, height)

                def _on_progress(sent: int, total: int):
                    if total > 0:
                        pct = max(0, min(100, int(sent * 100 / total)))
                        self.wallpaper_progress_updated.emit(pct)

                try:
                    res = self.device.upload_wallpaper(jpeg_data, slot2=slot2, progress_callback=_on_progress)
                except TypeError:
                    res = self.device.upload_wallpaper(jpeg_data, slot2=slot2)

                if res.get("success"):
                    self.wallpaper_upload_status_updated.emit("Wallpaper saved to device", str(self.theme_tokens["success_text"]), True)
                else:
                    self.wallpaper_upload_status_updated.emit(f"Error: {res.get('error', '?')}", str(self.theme_tokens["danger_text"]), True)
            except Exception as e:
                logger.error(f"Wallpaper image error: {e}")
                self.wallpaper_upload_status_updated.emit("Processing error", str(self.theme_tokens["danger_text"]), True)

        threading.Thread(target=_work, daemon=True).start()

    def _on_idle_mode_change(self, index):
        """Show/hide fields based on selected idle mode."""
        is_sleep_wake = index == 0
        is_cycle = index == 2
        is_sleep = index == 3

        self.idle_img1_label.setVisible(True)
        self.idle_img1.setVisible(True)

        self.idle_sleep_sec_label.setVisible(is_sleep_wake or is_sleep)
        self.idle_sleep_sec.setVisible(is_sleep_wake or is_sleep)
        self.idle_wake_sec_label.setVisible(is_sleep_wake)
        self.idle_wake_sec.setVisible(is_sleep_wake)

        self.idle_img2_label.setVisible(is_cycle)
        self.idle_img2.setVisible(is_cycle)
        self.idle_time1_sec_label.setVisible(is_cycle)
        self.idle_time1_sec.setVisible(is_cycle)
        self.idle_time2_sec_label.setVisible(is_cycle)
        self.idle_time2_sec.setVisible(is_cycle)

        QApplication.processEvents()
        self._adjust_window_size()

    def _send_idle_mode(self):
        index = self.idle_mode_dropdown.currentIndex()
        img1 = self.idle_img1.currentText()
        work = None

        if index == 0:
            try:
                wake_sec = int(self.idle_wake_sec.text())
                sleep_sec = int(self.idle_sleep_sec.text())
            except ValueError:
                wake_sec, sleep_sec = 120, 30
            if sleep_sec < 30:
                sleep_sec = 30
                self.idle_sleep_sec.setText(str(sleep_sec))
            work = lambda: self.device.set_idle_sleep_wake(img1, sleep_sec * 1000, wake_sec * 1000)  # noqa: E731
        elif index == 1:
            work = lambda: self.device.set_idle_single(img1)  # noqa: E731
        elif index == 2:
            img2 = self.idle_img2.currentText()
            try:
                time1_sec = int(self.idle_time1_sec.text())
                time2_sec = int(self.idle_time2_sec.text())
            except ValueError:
                time1_sec, time2_sec = 60, 60
            work = lambda: self.device.set_idle_cycle(img1, time1_sec * 1000, img2, time2_sec * 1000)  # noqa: E731
        elif index == 3:
            try:
                sleep_sec = int(self.idle_sleep_sec.text())
            except ValueError:
                sleep_sec = 30
            if sleep_sec < 30:
                sleep_sec = 30
                self.idle_sleep_sec.setText(str(sleep_sec))
            work = lambda: self.device.set_idle_sleep(img1, sleep_sec * 1000)  # noqa: E731

        if work is not None:
            self._send_device_command(work, self.idle_mode_feedback, "Idle mode set", self.btn_set_idle)

    def _send_timeout(self):
        try:
            qr_sec = int(self.timeout_qr.text())
            pf_sec = int(self.timeout_pf.text())
        except ValueError:
            qr_sec, pf_sec = 300, 20
        self._send_device_command(
            lambda: self.device.set_timeout(qr_sec * 1000, pf_sec * 1000),
            self.timeout_feedback,
            "Timeouts updated",
            self.btn_set_timeout,
        )

    def _send_buzzer_on(self):
        self._send_device_command(
            lambda: self.device.activate_buzzer(1), self.buzzer_feedback, "Buzzer enabled", self.btn_buzzer_on
        )

    def _send_buzzer_off(self):
        self._send_device_command(
            lambda: self.device.activate_buzzer(0), self.buzzer_feedback, "Buzzer disabled", self.btn_buzzer_off
        )

    def _send_volume(self):
        val = self.volume_slider.value()
        self._send_device_command(
            lambda: self.device.set_volume(val), self.volume_feedback, f"Volume set to {val}%", self.volume_slider
        )

    def _send_brightness(self):
        val = self.brightness_slider.value()
        self._send_device_command(
            lambda: self.device.set_brightness(val),
            self.brightness_feedback,
            f"Brightness set to {val}%",
            self.brightness_slider,
        )

    def _on_ble_segmented_changed(self, index: int):
        self._send_ble(index == 1)

    def _send_ble(self, enabled: bool):
        label = "ON" if enabled else "OFF"

        def _done(res):
            self._handle_command_result(res, self.ble_feedback, f"Bluetooth {label}")
            if res.get("success"):
                self._ble_is_on = enabled
                self._update_ble_buttons_style(enabled)

        self._run_device_task(lambda: self.device.set_ble(enabled), _done, controls=(self.ble_segmented,))

    def _query_device_settings(self):
        """Read volume, brightness, BLE and idle state on the worker and apply them to the controls."""
        if getattr(self, "_disposed", False) or not self.device.connected:
            return
        self._run_device_task(lambda: collect_device_settings(self.device), self._on_device_settings_loaded)

    def _on_device_settings_loaded(self, settings):
        if getattr(self, "_disposed", False) or not isinstance(settings, dict):
            return
        if "volume" in settings:
            vol = settings["volume"]
            self.volume_slider.blockSignals(True)
            self.volume_slider.setValue(vol)
            self.volume_slider.blockSignals(False)
            self.volume_val_label.setText(f"{vol}%")

        if "brightness" in settings:
            bright = settings["brightness"]
            self.brightness_slider.blockSignals(True)
            self.brightness_slider.setValue(bright)
            self.brightness_slider.blockSignals(False)
            self.brightness_val_label.setText(f"{bright}%")

        if "ble" in settings:
            self._update_ble_buttons_style(settings["ble"])
            self._ble_is_on = settings["ble"]

        if "ble_pin_changed" in settings:
            self._ble_pin_changed = settings["ble_pin_changed"]
            if getattr(self, "_is_visible", False):
                QTimer.singleShot(300, self._check_ble_pin_warning)

        if "idle" in settings:
            idle_cfg = settings["idle"]
            mode = (idle_cfg.get("mode") or "").upper()
            mode_map = {"SLEEP_WAKE": 0, "SINGLE": 1, "CYCLE": 2, "SLEEP": 3}
            if mode in mode_map:
                idx = mode_map[mode]
                self.idle_mode_dropdown.blockSignals(True)
                self.idle_mode_dropdown.setCurrentIndex(idx)
                self.idle_mode_dropdown.blockSignals(False)
                self._on_idle_mode_change(idx)

                if idx == 0:
                    img = idle_cfg.get("image_name") or "IMG1"
                    sleep_sec = _ms_to_seconds(idle_cfg.get("sleep_ms"), 30)
                    wake_sec = _ms_to_seconds(idle_cfg.get("wake_ms"), 120)
                    self.idle_img1.setCurrentText(img)
                    self.idle_sleep_sec.setText(str(sleep_sec))
                    self.idle_wake_sec.setText(str(wake_sec))
                elif idx == 1:
                    self.idle_img1.setCurrentText(idle_cfg.get("image_name") or "IMG1")
                elif idx == 2:
                    self.idle_img1.setCurrentText(idle_cfg.get("img1") or "IMG1")
                    self.idle_img2.setCurrentText(idle_cfg.get("img2") or "IMG2")
                    self.idle_time1_sec.setText(str(_ms_to_seconds(idle_cfg.get("time1"), 60)))
                    self.idle_time2_sec.setText(str(_ms_to_seconds(idle_cfg.get("time2"), 60)))
                elif idx == 3:
                    self.idle_img1.setCurrentText(idle_cfg.get("image_name") or "IMG1")
                    self.idle_sleep_sec.setText(str(_ms_to_seconds(idle_cfg.get("inactivity_ms"), 30)))

    def _update_ble_buttons_style(self, ble_on: bool):
        c = self.theme_tokens
        if hasattr(self, "ble_segmented"):
            self.ble_segmented.blockSignals(True)
            self.ble_segmented.setCurrentIndex(1 if ble_on else 0, animate=False)
            self.ble_segmented.blockSignals(False)
        if hasattr(self, "ble_icon_lbl"):
            icon_name = "bluetooth" if ble_on else "bluetooth_disabled"
            icon_color = str(c["accent"] if ble_on else c["text_muted"])
            self.ble_icon_lbl.setPixmap(_get_icon(icon_name, icon_color, size=16).pixmap(QSize(16, 16)))

    def _handle_command_result(self, res: dict, feedback_label: QLabel, success_text: str):
        if res.get("success"):
            self._show_feedback(feedback_label, success_text, str(self.theme_tokens["success_text"]))
        else:
            err = res.get("error") or "Unknown error"
            self._show_feedback(feedback_label, err, str(self.theme_tokens["warning_text"]))

    def _show_feedback(self, label, text, color="#1E8E3E"):
        label.setText(text)
        label.setStyleSheet(f"color: {color}; font-weight: 500;")
        label.setVisible(True)
        # One restartable timer per label so an older message never hides a newer one.
        timer = getattr(label, "_feedback_timer", None)
        if timer is None:
            timer = QTimer(label)
            timer.setSingleShot(True)
            # A C++ slot, not a Python lambda: the connection dies with the label, so a timer
            # outliving its flyout cannot call into a freed closure.
            timer.timeout.connect(label.hide)
            label._feedback_timer = timer
        timer.start(3000)

    def _fetch_languages(self):
        langs = get_languages()
        if not getattr(self, "_disposed", False):
            try:
                self.languages_loaded.emit(langs)
            except RuntimeError:
                pass

    @pyqtSlot(list)
    def _on_languages_loaded(self, langs: list[str]):
        if getattr(self, "_disposed", False):
            return
        self.language_dropdown.clear()
        if langs:
            self.language_dropdown.addItems(langs)
            self.language_dropdown.setEnabled(True)
            self.btn_update_language.setEnabled(True)
        else:
            self.language_dropdown.addItem("Failed to load languages")

    def _resolve_device_model(self) -> str | None:
        """Resolve the connected hardware model code without falling back to an assumed model."""
        model = getattr(self.device, "model", None) or extract_model_code(getattr(self.device, "device_id", None))
        if model:
            return model
        update_info = getattr(self.device, "firmware_update_info", None)
        if isinstance(update_info, dict) and update_info.get("model"):
            return str(update_info["model"])
        return None

    def _open_language_update_page(self):
        lang = self.language_dropdown.currentText()
        if not lang or "Loading" in lang or "Failed" in lang:
            return

        model = self._resolve_device_model()
        url = build_update_url(model=model, port=self.device.port, language=lang)
        self.device.suspend_auto_connect(120)
        if self.device.connected:
            self._run_device_task(self.device.disconnect)
        self.showMinimized()
        QDesktopServices.openUrl(QUrl(url))

    def _open_firmware_update_page(self):
        update_info = getattr(self.device, "firmware_update_info", None)
        url = update_info.get("update_url") if isinstance(update_info, dict) else None
        if not url:
            url = build_update_url(
                model=self._resolve_device_model(),
                firmware_version=getattr(self.device, "firmware_id", None),
                port=getattr(self.device, "port", None),
            )
        self.device.suspend_auto_connect(120)
        if self.device.connected:
            self._run_device_task(self.device.disconnect)
        self.showMinimized()
        QDesktopServices.openUrl(QUrl(url))

    def _rescan_ports(self):
        self._run_device_task(self.device.get_available_ports, self._on_ports_scanned, controls=(self.btn_rescan,))

    def _on_ports_scanned(self, ports):
        self.port_dropdown.clear()
        ch340_ports = [p for p in ports if p["is_ch340"]] if isinstance(ports, list) else []
        if not ch340_ports:
            self.port_dropdown.addItem("No NiziPOS devices found")
            return
        for p in ch340_ports:
            label = f"{p['port']} — {p['description']}"
            self.port_dropdown.addItem(label, p["port"])

    def _on_mode_segmented_changed(self, index: int):
        is_auto = index == 0
        self.device.enable_auto_connect(is_auto)
        self._on_status_updated(self.device.connected, self.device.port or "")

    def _update_theme_toggle_icon(self):
        c = self.theme_tokens
        if self._light_theme:
            self.btn_theme_toggle.setIcon(_get_icon("dark_mode", str(c["text_secondary"]), size=14))
            self.btn_theme_toggle.setToolTip("Switch to Dark Theme")
        else:
            self.btn_theme_toggle.setIcon(_get_icon("light_mode", str(c["warning_text"]), size=14))
            self.btn_theme_toggle.setToolTip("Switch to Light Theme")

    def _toggle_theme(self):
        from config import config

        next_mode = "dark" if self._light_theme else "light"
        config.set_theme_mode(next_mode)
        self.apply_theme()

    def apply_theme(self):
        """Re-apply light/dark stylesheet and re-tint all icons cleanly in one atomic repaint."""
        _base = Path(__file__).resolve().parent
        _arrow = (_base / "assets" / "dropdown_arrow.svg").as_posix()
        app = QApplication.instance()
        palette_lightness = app.palette().window().color().lightness() if app is not None else None
        self._light_theme = prefers_light_theme(palette_lightness=palette_lightness)
        self.theme_tokens = get_theme_tokens(self._light_theme)
        c = self.theme_tokens

        self.setUpdatesEnabled(False)
        try:
            self.setStyleSheet(get_flyout_stylesheet(self._light_theme, _arrow))
            self.mode_segmented.set_theme(self._light_theme)
            if hasattr(self, "ble_segmented"):
                self.ble_segmented.set_theme(self._light_theme)
            self.page_selector.set_theme(self._light_theme)
            self._update_theme_toggle_icon()

            self.btn_rescan.setIcon(_get_icon("refresh", str(c["text_secondary"]), size=14))
            self.btn_settings.setIcon(_get_icon("settings", str(c["text_muted"]), size=14))
            self.btn_quit.setIcon(_get_icon("logout", str(c["text_muted"]), size=14))
            self.btn_update_firmware.setIcon(_get_icon("download", str(c["text_primary"]), size=14))
            for btn, icon_name, col in (
                (self.btn_select_wallpaper, "folder_open", c["text_primary"]),
                (self.btn_select_preview, "folder_open", c["text_primary"]),
                (self.btn_open_log, "folder_open", c["text_primary"]),
                (self.btn_refresh_log, "refresh", c["text_primary"]),
                (self.btn_idle, "bedtime", c["text_secondary"]),
                (self.btn_wake, "light_mode", c["text_secondary"]),
                (self.btn_quick_wait, "hourglass_top", c["text_secondary"]),
                (self.btn_quick_pass, "check_circle", c["text_secondary"]),
                (self.btn_restart, "restart_alt", c["text_secondary"]),
                (self.btn_format, "delete_forever", c["danger_text"]),
                (self.btn_update_language, "download", c["text_primary"]),
                (self.btn_buzzer_on, "notifications", c["text_primary"]),
                (self.btn_buzzer_off, "notifications_off", c["text_primary"]),
                (self.btn_ble_change_pin, "key", c["text_primary"]),
                (self.btn_ble_reset_pin, "lock_reset", c["text_primary"]),
            ):
                btn.setIcon(_get_icon(icon_name, str(col), size=16))
                btn.setIconSize(QSize(16, 16))
            self._update_ble_buttons_style(getattr(self, "_ble_is_on", False))
            if hasattr(self, "_wall_title"):
                self._wall_title.setStyleSheet(f"font-weight: 600; color: {c['text_primary']}; font-size: 9.5pt;")
            if hasattr(self, "_temp_title"):
                self._temp_title.setStyleSheet(f"font-weight: 600; color: {c['text_primary']}; font-size: 9.5pt;")
            self._refresh_status_theme_colors()
        finally:
            self.setUpdatesEnabled(True)
            self.update()

    def _refresh_status_theme_colors(self):
        """Update status card colors/icons on theme change without re-querying device or resizing window."""
        c = self.theme_tokens
        connected = bool(self.device.connected)
        dot_color = c["success"] if connected else c["placeholder"]
        self.status_dot.setStyleSheet(f"background-color: {dot_color}; border-radius: 5px;")
        self.status_label.setStyleSheet(f"color: {c['text_primary']}; font-size: 11.5pt; font-weight: 700;")
        self.update_available_label.setStyleSheet(
            f"color: {c['warning_text']}; font-size: 8.5pt; font-weight: 600; background: transparent;"
        )
        if connected:
            self.btn_action.setIcon(_get_icon("link_off", str(c["text_primary"]), size=16))
        else:
            self.btn_action.setIcon(_get_icon("link", "#ffffff", size=16))
        self.btn_action.setIconSize(QSize(16, 16))

    def _apply_device_screen_profile(self):
        caps = get_device_capabilities(getattr(self.device, "device_id", None))
        if caps:
            idx = caps["screen_index"]
            self.preview_size.setCurrentIndex(idx)
            self.preview_size.setEnabled(False)
            self.wallpaper_size.setCurrentIndex(idx)
            self.wallpaper_size.setEnabled(False)
            has_buzzer = bool(caps["has_buzzer"])
        else:
            self.preview_size.setEnabled(True)
            self.wallpaper_size.setEnabled(True)
            has_buzzer = False

        self.buzzer_container.setVisible(has_buzzer)
        self.buzzer_section_label.setVisible(has_buzzer)

    # ── Slot handlers ────────────────────────────────────────────────────

    @pyqtSlot(str, str, bool)
    def _on_upload_status(self, text, color, enable):
        self._show_feedback(self.preview_feedback, text, color)
        self.btn_upload_preview.setText("Show Preview on Device")
        self.btn_upload_preview.setEnabled(enable)

    @pyqtSlot(int)
    def _on_wallpaper_upload_progress(self, pct: int):
        self.btn_upload_wallpaper.setText(f"Uploading… {pct}%")

    @pyqtSlot(str, str, bool)
    def _on_wallpaper_upload_status(self, text, color, enable):
        self._show_feedback(self.wallpaper_feedback, text, color)
        self.btn_upload_wallpaper.setText("Save Wallpaper to Device")
        self.btn_upload_wallpaper.setEnabled(enable)

    @pyqtSlot(bool, str)
    def _on_status_updated(self, connected, port):
        c = self.theme_tokens
        if connected:
            self._apply_device_screen_profile()
            self._query_device_settings()

            self.status_dot.setStyleSheet(
                f"background-color: {c['success']}; border-radius: 5px;"
            )
            self.status_label.setText("Connected")
            self.status_label.setStyleSheet(
                f"color: {c['text_primary']}; font-size: 11.5pt; font-weight: 700;"
            )
            fw = getattr(self.device, "firmware_id", None)
            fw_clean = fw.strip().lstrip("vV") if isinstance(fw, str) else ""
            meta = f"{port}" + (f" · v{fw_clean}" if fw_clean else "")
            self.instruction_label.setText(meta)
            self.instruction_label.setVisible(True)
            self.firmware_label.setVisible(False)

            update_info = getattr(self.device, "firmware_update_info", None)
            has_update = isinstance(update_info, dict) and bool(update_info.get("update_available"))
            if has_update:
                latest = update_info.get("latest_clean", "")
                latest_str = f" {latest}" if isinstance(latest, str) and latest else ""
                self.update_available_label.setText(f"Update available:{latest_str}")
                self.update_banner.setVisible(True)
                self.update_available_label.setVisible(True)
                self.btn_update_firmware.setVisible(True)
            else:
                self.update_banner.setVisible(False)
                self.update_available_label.setVisible(False)
                self.btn_update_firmware.setVisible(False)

            self.btn_action.setText("Disconnect")
            self.btn_action.setIcon(_get_icon("link_off", str(c["text_primary"]), size=16))
            self.btn_action.setIconSize(QSize(16, 16))
            self.btn_action.setObjectName("disconnectBtn")
            self.btn_action.setStyleSheet("")
            self.btn_action.style().unpolish(self.btn_action)
            self.btn_action.style().polish(self.btn_action)
            self.btn_action.setEnabled(True)

            self.commands_container.setVisible(True)
            self.port_selection_container.setVisible(False)
            QTimer.singleShot(10, self._clear_all_focus)
            if getattr(self, "preview_file_path", None):
                self.btn_upload_preview.setEnabled(True)
            if getattr(self, "wallpaper_file_path", None):
                self.btn_upload_wallpaper.setEnabled(True)
        else:
            self.preview_size.setEnabled(True)
            self.wallpaper_size.setEnabled(True)
            self.status_dot.setStyleSheet(
                f"background-color: {c['placeholder']}; border-radius: 5px;"
            )
            self.status_label.setText("Disconnected")
            self.status_label.setStyleSheet(
                f"color: {c['text_primary']}; font-size: 11.5pt; font-weight: 700;"
            )
            self.instruction_label.setText("Plug in device to get started.")
            self.firmware_label.setVisible(False)
            self.update_banner.setVisible(False)
            self.update_available_label.setVisible(False)
            self.btn_update_firmware.setVisible(False)
            self.btn_action.setText("Connect")
            self.btn_action.setIcon(_get_icon("link", "#ffffff", size=16))
            self.btn_action.setIconSize(QSize(16, 16))
            self.btn_action.setObjectName("connectBtn")
            self.btn_action.setStyleSheet("")
            self.btn_action.style().unpolish(self.btn_action)
            self.btn_action.style().polish(self.btn_action)
            self.btn_action.setEnabled(True)

            self.commands_container.setVisible(False)

            is_manual = self.mode_segmented.currentIndex() == 1
            self.port_selection_container.setVisible(is_manual)
            self.instruction_label.setVisible(not is_manual)
            QTimer.singleShot(10, self._clear_all_focus)

            if is_manual:
                self._rescan_ports()

        self._adjust_window_size()
        QTimer.singleShot(20, self._adjust_window_size)

    def _adjust_window_size(self):
        if getattr(self, "_disposed", False):
            return
        if hasattr(self, "scroll_content") and self.scroll_content.layout():
            self.scroll_content.layout().activate()
        self.scroll_content.adjustSize()
        header_h = self.header_widget.sizeHint().height() if hasattr(self, "header_widget") else 0
        footer_h = self.footer_widget.sizeHint().height() if hasattr(self, "footer_widget") else 0
        req_height = header_h + self.scroll_content.sizeHint().height() + footer_h + 4
        prev_h = self.height()
        screen = QGuiApplication.screenAt(self.frameGeometry().center()) or QGuiApplication.primaryScreen()
        max_height = int(screen.availableGeometry().height() * 0.90) if screen else 800
        target_height = min(req_height, max_height)
        self.resize(self.width(), target_height)
        if self.isVisible() and screen is not None and abs(target_height - prev_h) > 1:
            geo = screen.availableGeometry()
            x = geo.x() + (geo.width() - self.width()) // 2
            y = geo.y() + (geo.height() - target_height) // 2
            self.move(x, y)

    def _manual_connect(self):
        if self.device.connected:
            self._run_device_task(self.device.disconnect, controls=(self.btn_action,))
        else:
            selected_port = self.port_dropdown.currentData()
            self.btn_action.setEnabled(False)
            self.btn_action.setText("Connecting…")
            self.btn_action.setIcon(_get_icon("hourglass_top", "#ffffff", size=15))
            self.btn_action.setIconSize(QSize(15, 15))

            def _done(res):
                if not res.get("success", False):
                    self._on_status_updated(self.device.connected, self.device.port or "")

            self._run_device_task(lambda: self.device.connect(port=selected_port), _done)

    def _quit_app(self):
        self.hide()
        if self.on_quit_callback:
            self.on_quit_callback()

    def _open_settings(self):
        from ui_components import SettingsDialog
        dlg = SettingsDialog(self)
        dlg.exec()
        dlg.deleteLater()

    def _open_log_file(self):
        from config import config
        log_file = config.config_dir / "app.log"
        if log_file.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(log_file.as_posix()))

    def _refresh_logs(self):
        from config import config
        log_file = config.config_dir / "app.log"
        if log_file.exists():
            try:
                with open(log_file, "r", encoding="utf-8") as f:
                    lines = f.readlines()
                self.log_display.setPlainText("".join(lines[-50:]))
            except Exception as e:
                self.log_display.setPlainText(f"Failed to read log: {e}")
        else:
            self.log_display.setPlainText("Log file does not exist yet.")

    def showEvent(self, event):
        super().showEvent(event)
        self._refresh_logs()
        self._adjust_window_size()
        QTimer.singleShot(20, self._adjust_window_size)
        QTimer.singleShot(50, self._clear_all_focus)
        QTimer.singleShot(400, self._check_ble_pin_warning)

    def _check_ble_pin_warning(self):
        if getattr(self, "_disposed", False):
            return
        if not self.device.connected:
            return
        if not getattr(self, "_ble_is_on", False):
            return
        if getattr(self, "_ble_pin_changed", True):
            return

        dlg = ModernPromptDialog(
            parent=self,
            title="BLE Security Warning",
            headline_text="Default BLE PIN Active",
            info_text="Default BLE PIN active. Set a custom PIN.",
            yes_text="Change PIN",
            no_text="Dismiss",
        )
        dlg.exec()
        accepted = dlg.is_accepted
        dlg.deleteLater()
        if accepted:
            self._show_change_pin_dialog()

    def _show_change_pin_dialog(self):
        from ui_components import BleChangePinDialog
        dlg = BleChangePinDialog(parent=self)
        dlg.exec()
        old_pin, new_pin = dlg.old_pin, dlg.new_pin
        dlg.deleteLater()
        if not (old_pin and new_pin):
            return

        def _done(res):
            if res.get("success"):
                self._show_feedback(
                    self.ble_feedback,
                    "BLE PIN changed. Device is rebooting…",
                    str(self.theme_tokens["success_text"]),
                )
            else:
                err = res.get("response") or res.get("error") or "Unknown error"
                self._show_feedback(
                    self.ble_feedback,
                    f"PIN change failed: {err}",
                    str(self.theme_tokens["warning_text"]),
                )

        self._run_device_task(
            lambda: self.device.change_ble_pin(old_pin, new_pin), _done, controls=(self.btn_ble_change_pin,)
        )

    def _confirm_reset_pin(self):
        dlg = ModernPromptDialog(
            parent=self,
            title="Reset BLE PIN",
            headline_text="Reset BLE PIN",
            info_text="Restore factory BLE PIN and reboot device.",
            yes_text="Reset PIN",
            no_text="Cancel",
        )
        dlg.exec()
        accepted = dlg.is_accepted
        dlg.deleteLater()
        if not accepted:
            return

        def _done(res):
            if res.get("success"):
                self._show_feedback(
                    self.ble_feedback,
                    "BLE PIN reset. Device is rebooting…",
                    str(self.theme_tokens["success_text"]),
                )
            else:
                err = res.get("response") or res.get("error") or "Unknown error"
                self._show_feedback(
                    self.ble_feedback,
                    f"PIN reset failed: {err}",
                    str(self.theme_tokens["warning_text"]),
                )

        self._run_device_task(self.device.reset_ble_pin, _done, controls=(self.btn_ble_reset_pin,))

    # ── Window management ────────────────────────────────────────────────

    def closeEvent(self, event):
        event.ignore()
        self.hide()

    def dispose(self):
        """Cleanly release timers, callbacks, and Qt resources on programmatic teardown."""
        self._disposed = True
        if self._page_anim is not None:
            self._page_anim.stop()
        # Drop queued device requests; an in-flight one finishes on the worker and is discarded.
        self._device_executor.shutdown(wait=False, cancel_futures=True)
        if hasattr(self, "device") and self.device is not None:
            try:
                self.device.set_status_callback(None)
            except Exception:
                pass
        self.hide()
        self.deleteLater()

    @pyqtSlot()
    def _toggle_internal(self):
        if self._is_visible and self.isVisible() and not self.isMinimized():
            self.hide()
        else:
            self.show_window()

    def toggle(self):
        self.toggle_visibility.emit()

    def show_window(self):
        self._adjust_window_size()
        screen = QApplication.primaryScreen()
        geo = screen.availableGeometry()
        x = geo.x() + (geo.width() - self.width()) // 2
        y = geo.y() + (geo.height() - self.height()) // 2
        self.move(x, y)
        self.showNormal()
        self.raise_()
        self.activateWindow()
        self._is_visible = True
        self._clear_all_focus()
        QTimer.singleShot(50, self._clear_all_focus)

        if platform.system() == "Darwin":
            os.system(
                "osascript -e 'tell application \"System Events\" to set frontmost of every process whose name is \"NiziPOSConnector\" to true' >/dev/null 2>&1"
            )

    def _clear_all_focus(self):
        if getattr(self, "_disposed", False):
            return
        fw = QApplication.focusWidget()
        if fw and fw is not self:
            fw.clearFocus()
        self.setFocus()

    def mousePressEvent(self, event):
        self._clear_all_focus()
        super().mousePressEvent(event)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.MouseButtonPress:
            if not isinstance(obj, (QLineEdit, QTextEdit, SafeComboBox)):
                self._clear_all_focus()
        return super().eventFilter(obj, event)

    def hide(self):
        super().hide()
        self._is_visible = False

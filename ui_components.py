import logging
import math
from pathlib import Path
import sys
from typing import Optional

from PyQt6.QtCore import (
    QEasingCurve,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    pyqtProperty,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QIcon,
    QIconEngine,
    QPainter,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QProgressDialog,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyleOptionButton,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from security import CUSTOM_API_KEY_MAX_LEN, CUSTOM_API_KEY_MIN_LEN
from theme_support import (
    get_dialog_stylesheet,
    get_progress_dialog_stylesheet,
    get_theme_tokens,
    prefers_light_theme,
)

logger = logging.getLogger(__name__)


def _resolve_asset_path(filename: str) -> str:
    """Resolve an asset file path safely whether running from source or frozen executable."""
    candidates = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidates.append(Path(sys._MEIPASS) / "assets" / filename)
    candidates.append(Path(__file__).resolve().parent / "assets" / filename)
    candidates.append(Path.cwd() / "assets" / filename)
    candidates.append(Path(sys.executable).parent / "assets" / filename)
    for c in candidates:
        if c.exists():
            return c.as_posix()
    return (Path(__file__).resolve().parent / "assets" / filename).as_posix()


class _TintedSvgIconEngine(QIconEngine):
    """DPI-aware vector SVG QIconEngine that renders crisply at any fractional display scale."""

    def __init__(self, svg_path: str, color_hex: Optional[str]):
        super().__init__()
        self._svg_path = svg_path
        self._color_hex = color_hex

    def _render_pixmap(self, logical_size: QSize, dpr: float, mode: QIcon.Mode) -> QPixmap:
        from PyQt6.QtSvg import QSvgRenderer

        w = max(1, logical_size.width())
        h = max(1, logical_size.height())
        scale = max(1.0, float(dpr))
        px_w = max(1, math.ceil(w * scale))
        px_h = max(1, math.ceil(h * scale))

        pm = QPixmap(px_w, px_h)
        pm.fill(Qt.GlobalColor.transparent)
        renderer = QSvgRenderer(self._svg_path)
        if renderer.isValid():
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            renderer.render(p, QRectF(0, 0, px_w, px_h))
            fill_col = QColor(self._color_hex) if self._color_hex else None
            if mode == QIcon.Mode.Disabled:
                fill_col = QColor(self._color_hex) if self._color_hex else QColor("#9ca3af")
                fill_col.setAlphaF(0.42)
            if fill_col is not None:
                p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
                p.fillRect(pm.rect(), fill_col)
            p.end()
        pm.setDevicePixelRatio(scale)
        return pm

    def paint(self, painter: QPainter, rect: QRect, mode: QIcon.Mode, state: QIcon.State):
        if rect.isEmpty():
            return
        dev = painter.device()
        dpr = dev.devicePixelRatioF() if dev is not None else 1.0
        pm = self._render_pixmap(rect.size(), dpr, mode)
        painter.drawPixmap(rect, pm)

    def pixmap(self, size: QSize, mode: QIcon.Mode, state: QIcon.State) -> QPixmap:
        screens = QGuiApplication.screens()
        dpr = max((s.devicePixelRatio() for s in screens), default=2.0)
        return self._render_pixmap(size, dpr, mode)

    def clone(self) -> QIconEngine:
        return _TintedSvgIconEngine(self._svg_path, self._color_hex)


def tint_icon(asset_rel_path: str, color_hex: Optional[str] = None, size: int = 16) -> QIcon:
    """Return a crisp, DPI-aware tinted vector QIcon for normal and disabled states."""
    path = _resolve_asset_path(asset_rel_path)
    if path.lower().endswith(".svg") and Path(path).is_file():
        try:
            from PyQt6.QtSvg import QSvgRenderer

            if QSvgRenderer(path).isValid():
                return QIcon(_TintedSvgIconEngine(path, color_hex))
        except Exception:
            pass

    base_icon = QIcon(path)
    if base_icon.isNull() or not color_hex:
        return base_icon

    scale = 2
    px_size = size * scale
    pixmap = base_icon.pixmap(QSize(px_size, px_size))
    if pixmap.isNull():
        return base_icon

    tinted = QPixmap(pixmap.size())
    tinted.fill(Qt.GlobalColor.transparent)
    painter = QPainter(tinted)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.drawPixmap(0, 0, pixmap)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    painter.fillRect(tinted.rect(), QColor(color_hex))
    painter.end()
    tinted.setDevicePixelRatio(scale)
    return QIcon(tinted)


class CenteredPushButton(QPushButton):
    """QPushButton that centers icon and text optically along the same horizontal axis."""

    def paintEvent(self, event):
        opt = QStyleOptionButton()
        self.initStyleOption(opt)

        cr = self.style().subElementRect(
            QStyle.SubElement.SE_PushButtonContents, opt, self
        )
        if cr.isEmpty():
            cr = self.rect()

        icon = QIcon(opt.icon)
        text = opt.text
        icon_size = QSize(opt.iconSize)

        # Let QStyle draw the full stylesheet background, border, hover, and pressed bezel
        opt.icon = QIcon()
        opt.text = ""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.style().drawControl(QStyle.ControlElement.CE_PushButton, opt, painter, self)

        has_icon = (
            not icon.isNull() and icon_size.isValid() and not icon_size.isEmpty()
        )
        disp_text = (
            text.replace("&&", "\x00").replace("&", "").replace("\x00", "&")
            if text
            else ""
        )
        fm = QFontMetricsF(self.font())
        text_w = fm.horizontalAdvance(disp_text) if disp_text else 0.0
        icon_w = icon_size.width() if has_icon else 0
        icon_h = icon_size.height() if has_icon else 0
        gap = 5 if (has_icon and disp_text) else 0
        total_w = icon_w + gap + text_w

        start_x = max(float(cr.x()), cr.x() + (cr.width() - total_w) / 2.0)
        center_y = cr.y() + cr.height() / 2.0

        if has_icon:
            ix = round(start_x)
            iy = round(center_y - icon_h / 2.0)
            mode = (
                QIcon.Mode.Normal
                if (opt.state & QStyle.StateFlag.State_Enabled)
                else QIcon.Mode.Disabled
            )
            state = (
                QIcon.State.On
                if (opt.state & QStyle.StateFlag.State_On)
                else QIcon.State.Off
            )
            icon.paint(
                painter,
                QRect(ix, iy, icon_w, icon_h),
                Qt.AlignmentFlag.AlignCenter,
                mode,
                state,
            )

        if text:
            text_x = start_x + icon_w + gap
            # Align visual cap-height center to button center rather than raw ascent+descent box
            dy = -((fm.ascent() - fm.descent()) - fm.capHeight()) / 2.0
            opt.text = text
            opt.iconSize = QSize(0, 0)
            pad_x = 6
            opt.rect = QRect(
                round(text_x - pad_x),
                round(cr.y() + dy),
                round(text_w + pad_x * 2),
                cr.height(),
            )
            self.style().drawControl(
                QStyle.ControlElement.CE_PushButtonLabel, opt, painter, self
            )

        painter.end()


class CompactItemDelegate(QStyledItemDelegate):
    """Item delegate enforcing consistent compact row height across dropdowns and lists."""

    def __init__(self, row_height: int = 28, parent=None):
        super().__init__(parent)
        self._row_height = row_height

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        return QSize(size.width(), self._row_height)


class DotBadgeLabel(QLabel):
    """Pill status badge that paints a vertically centered vector indicator dot."""

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self._dot_color = QColor("#ef4444")

    def set_dot_color(self, color_hex: str):
        self._dot_color = QColor(color_hex)
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._dot_color)
        dot_d = 6.0
        dot_x = 9.0
        dot_y = (self.height() - dot_d) / 2.0
        painter.drawEllipse(QRectF(dot_x, dot_y, dot_d, dot_d))
        painter.end()


def elide_middle(text: str, max_chars: int = 30) -> str:
    """Shorten a long domain or token with middle ellipsis so modal lines stay compact."""
    cleaned = (text or "").strip()
    if len(cleaned) <= max_chars or max_chars < 9:
        return cleaned
    head = (max_chars - 1) // 2
    tail = max_chars - 1 - head
    return f"{cleaned[:head]}…{cleaned[-tail:]}"


def center_on_parent_or_screen(widget: QWidget) -> None:
    """Center a dialog over its visible parent window or the active screen."""
    widget.adjustSize()
    parent = widget.parentWidget()
    if parent is not None and parent.isVisible():
        target_rect = parent.window().frameGeometry()
        screen = (
            QGuiApplication.screenAt(target_rect.center())
            or QGuiApplication.primaryScreen()
        )
    else:
        screen = (
            QGuiApplication.screenAt(QCursor.pos())
            or QGuiApplication.primaryScreen()
        )
        target_rect = screen.availableGeometry() if screen is not None else QRect()
    if screen is not None:
        avail = screen.availableGeometry()
        w = widget.width()
        h = widget.height()
        x = target_rect.center().x() - w // 2
        y = target_rect.center().y() - h // 2
        x = max(avail.left() + 8, min(x, avail.right() - w - 8))
        y = max(avail.top() + 8, min(y, avail.bottom() - h - 8))
        widget.move(x, y)


def make_hairline_divider() -> QFrame:
    """Create a 1px Apple HIG hairline inset separator."""
    line = QFrame()
    line.setObjectName("hairline")
    line.setFrameShape(QFrame.Shape.HLine)
    line.setFixedHeight(1)
    return line


def make_section_header(text: str) -> QLabel:
    """Create a calm sentence-case Settings section header."""
    lbl = QLabel(text)
    lbl.setObjectName("sectionHeader")
    return lbl


class InsetGroupedCard(QFrame):
    """Elevated rounded grouped container matching SwiftUI InsetGroupedListStyle."""

    def __init__(self, object_name: str = "groupedCard", parent=None):
        super().__init__(parent)
        self.setObjectName(object_name)
        self.setFrameShape(QFrame.Shape.NoFrame)


class SwiftSegmentedControl(QWidget):
    """
    Apple HIG segmented control with spring-animated sliding capsule thumb.
    Provides a QComboBox-compatible index/text API for clean drop-in control.
    """

    currentIndexChanged = pyqtSignal(int)

    def __init__(self, items: list[str], parent=None):
        super().__init__(parent)
        self._items = list(items)
        self._current_index = 0
        self._thumb_pos = 0.0
        self._pressed_index = -1
        self._hover_index = -1
        self._is_light = prefers_light_theme()

        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedHeight(30)
        self.setMinimumWidth(max(120, len(self._items) * 68))
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

        self._anim = QPropertyAnimation(self, b"thumbPos", self)
        self._anim.setDuration(180)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    @pyqtProperty(float)
    def thumbPos(self) -> float:
        return self._thumb_pos

    @thumbPos.setter
    def thumbPos(self, val: float):
        self._thumb_pos = float(val)
        self.update()

    def count(self) -> int:
        return len(self._items)

    def itemText(self, index: int) -> str:
        return self._items[index]

    def currentIndex(self) -> int:
        return self._current_index

    def currentText(self) -> str:
        if 0 <= self._current_index < len(self._items):
            return self._items[self._current_index]
        return ""

    def setCurrentIndex(self, index: int, animate: bool = True):
        if not (0 <= index < len(self._items)):
            return
        changed = index != self._current_index
        self._current_index = index
        if animate and self.isVisible():
            self._anim.stop()
            self._anim.setStartValue(self._thumb_pos)
            self._anim.setEndValue(float(index))
            self._anim.start()
        else:
            self._thumb_pos = float(index)
            self.update()
        if changed:
            self.currentIndexChanged.emit(index)

    def set_theme(self, is_light: bool):
        self._is_light = is_light
        self.update()

    def _index_at_x(self, x: float) -> int:
        if not self._items:
            return -1
        w = max(1.0, float(self.width()))
        idx = int((x / w) * len(self._items))
        return max(0, min(len(self._items) - 1, idx))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed_index = self._index_at_x(event.position().x())
            self.update()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        idx = self._index_at_x(event.position().x())
        if idx != self._hover_index:
            self._hover_index = idx
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self._hover_index = -1
        self._pressed_index = -1
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            idx = self._index_at_x(event.position().x())
            self._pressed_index = -1
            if idx != -1:
                self.setCurrentIndex(idx, animate=True)
            self.update()
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        if not self._items:
            return
        c = get_theme_tokens(self._is_light)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        painter.setPen(
            QPen(QColor(0, 0, 0, 14) if self._is_light else QColor(255, 255, 255, 12), 1.0)
        )
        painter.setBrush(QColor(c.get("segmented_track", c["tertiary_bg"])))
        painter.drawRoundedRect(rect, 8.0, 8.0)

        n = len(self._items)
        pad = 3.0
        seg_w = (self.width() - 2 * pad) / n
        thumb_x = pad + self._thumb_pos * seg_w
        thumb_rect = QRectF(thumb_x, pad, seg_w, self.height() - 2 * pad)

        # Subtle thumb elevation
        if self._is_light:
            painter.setPen(QPen(QColor(0, 0, 0, 14), 1.0))
        else:
            painter.setPen(QPen(QColor(255, 255, 255, 14), 1.0))
        painter.setBrush(QColor(c["segmented_thumb"]))
        painter.drawRoundedRect(thumb_rect, 6.0, 6.0)

        # Subtle segment separators between inactive items
        sep_color = QColor(c["text_muted"])
        sep_color.setAlpha(45)
        painter.setPen(QPen(sep_color, 1.0))
        for i in range(1, n):
            if abs(i - 0.5 - self._thumb_pos) < 0.7 or abs(i + 0.5 - self._thumb_pos) < 0.7:
                continue
            sx = pad + i * seg_w
            painter.drawLine(int(sx), 7, int(sx), self.height() - 7)

        # Labels
        base_font = painter.font()
        base_font.setPointSizeF(9.0)
        for i, label in enumerate(self._items):
            seg_rect = QRectF(pad + i * seg_w, 0, seg_w, self.height())
            is_active = i == self._current_index
            f = QFont(base_font)
            f.setWeight(QFont.Weight.DemiBold if is_active else QFont.Weight.Medium)
            painter.setFont(f)
            if is_active:
                painter.setPen(QColor(c["text_primary"]))
            elif i == self._hover_index:
                painter.setPen(QColor(c["text_primary"]))
            else:
                painter.setPen(QColor(c["text_muted"]))
            if self._pressed_index == i and not is_active:
                seg_rect.adjust(0, 0.5, 0, 0.5)
            painter.drawText(seg_rect, Qt.AlignmentFlag.AlignCenter, label)

        painter.end()


class SwiftTabBar(QWidget):
    """
    Single-row 7-column Apple pill tab strip for the Control Panel sections.
    Exposes QComboBox-compatible count/itemText/currentIndex/setCurrentIndex API.
    """

    currentIndexChanged = pyqtSignal(int)

    def __init__(self, tabs: list[tuple[str, str, str]], parent=None):
        """
        tabs: list of (full_title, short_label, icon_name)
        """
        super().__init__(parent)
        self._tabs = list(tabs)
        self._current_index = 0
        self._buttons: list[QPushButton] = []
        self._icon_labels: list[QLabel] = []
        self._text_labels: list[QLabel] = []
        self._is_light = prefers_light_theme()

        self.setObjectName("swiftTabBar")
        row = QHBoxLayout(self)
        row.setContentsMargins(4, 4, 4, 4)
        row.setSpacing(3)

        for idx, (full_title, short_label, _icon_name) in enumerate(self._tabs):
            btn = QPushButton("")
            btn.setToolTip(full_title)
            btn.setCheckable(True)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFixedHeight(46)
            btn.clicked.connect(lambda _checked=False, i=idx: self.setCurrentIndex(i))

            inner = QVBoxLayout(btn)
            inner.setContentsMargins(2, 5, 2, 4)
            inner.setSpacing(2)
            inner.setAlignment(Qt.AlignmentFlag.AlignCenter)

            icon_lbl = QLabel()
            icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            icon_lbl.setFixedSize(16, 16)
            icon_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            icon_lbl.setStyleSheet("background: transparent; border: none;")

            text_lbl = QLabel(short_label)
            text_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            text_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

            inner.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignHCenter)
            inner.addWidget(text_lbl, 0, Qt.AlignmentFlag.AlignHCenter)

            row.addWidget(btn, 1)
            self._buttons.append(btn)
            self._icon_labels.append(icon_lbl)
            self._text_labels.append(text_lbl)

        self._refresh_styles()

    def count(self) -> int:
        return len(self._tabs)

    def itemText(self, index: int) -> str:
        return self._tabs[index][0]

    def currentIndex(self) -> int:
        return self._current_index

    def setCurrentIndex(self, index: int):
        if not (0 <= index < len(self._tabs)):
            return
        changed = index != self._current_index
        self._current_index = index
        self._refresh_styles()
        if changed:
            self.currentIndexChanged.emit(index)

    def set_theme(self, is_light: bool):
        self._is_light = is_light
        self._refresh_styles()

    def _refresh_styles(self):
        c = get_theme_tokens(self._is_light)
        self.setStyleSheet(
            f"QWidget#swiftTabBar {{ background-color: {c['tertiary_bg']}; border-radius: 10px; }}"
        )
        for idx, btn in enumerate(self._buttons):
            active = idx == self._current_index
            btn.setChecked(active)
            icon_name = self._tabs[idx][2]
            icon_color = c["accent"] if active else c["text_muted"]
            pm = tint_icon(f"icons/{icon_name}.svg", icon_color, size=16).pixmap(QSize(16, 16))
            self._icon_labels[idx].setPixmap(pm)

            text_col = c["text_primary"] if active else c["text_muted"]
            weight = 600 if active else 500
            self._text_labels[idx].setStyleSheet(
                f"color: {text_col}; font-size: 8pt; font-weight: {weight}; background: transparent; border: none;"
            )

            if active:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {c['segmented_thumb']}; "
                    f"border: 1px solid {c['border']}; border-radius: 7px; padding: 0px; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background: transparent; "
                    f"border: 1px solid transparent; border-radius: 7px; padding: 0px; }} "
                    f"QPushButton:hover {{ background-color: {c['tab_hover_bg']}; }}"
                )


class ModernPromptDialog(QDialog):
    """Apple HIG alert / confirmation sheet."""

    def __init__(
        self,
        parent=None,
        title="Prompt",
        headline_text="",
        info_text="",
        yes_text="Yes",
        no_text="No",
        min_width=340,
        min_height=0,
    ):
        super().__init__(parent)
        self._accepted = False

        is_light = prefers_light_theme()
        colors = get_theme_tokens(is_light)

        self.setWindowTitle(title)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowCloseButtonHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.MSWindowsFixedSizeDialogHint
        )
        self.setMinimumWidth(min_width)
        self.setMaximumWidth(max(min_width + 20, 380))
        if min_height > 0:
            self.setMinimumHeight(min_height)

        headline = QLabel(headline_text)
        headline.setObjectName("headlineLabel")
        headline.setWordWrap(True)
        headline.setStyleSheet(
            f"color:{colors['text_primary']}; font-size: 12pt; font-weight: 700; letter-spacing: -0.2px;"
        )
        self.headline_label = headline

        info_lbl = QLabel(info_text)
        info_lbl.setObjectName("infoLabel")
        info_lbl.setWordWrap(True)
        info_lbl.setStyleSheet(f"color:{colors['text_muted']}; font-size: 9.5pt;")
        self.info_label = info_lbl

        yes_btn = CenteredPushButton(yes_text)
        yes_btn.setObjectName("yesBtn")
        yes_btn.setFixedHeight(30)
        yes_btn.setMinimumWidth(72)
        yes_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        no_btn = CenteredPushButton(no_text)
        no_btn.setObjectName("noBtn")
        no_btn.setFixedHeight(30)
        no_btn.setMinimumWidth(68)
        no_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        def _accept():
            self._accepted = True
            self.accept()

        yes_btn.clicked.connect(_accept)
        no_btn.clicked.connect(self.reject)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)
        btn_row.addWidget(no_btn)
        btn_row.addWidget(yes_btn)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 18)
        root.setSpacing(8)
        root.addWidget(headline)
        root.addWidget(info_lbl)
        root.addSpacing(6)
        root.addLayout(btn_row)

        self.setStyleSheet(get_dialog_stylesheet(is_light))
        self.adjustSize()
        self.setFixedSize(self.size())

    def showEvent(self, event):
        super().showEvent(event)
        center_on_parent_or_screen(self)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            event.accept()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event):
        self._accepted = False
        self.reject()
        event.accept()

    @property
    def is_accepted(self) -> bool:
        return self._accepted


class ModernProgressDialog(QProgressDialog):
    """Apple HIG progress dialog for OTA downloads."""

    def __init__(self, parent=None, title="Progress", label_text="Loading…", min_width=360, min_height=145):
        super().__init__(label_text, "Cancel", 0, 0, parent)
        is_light = prefers_light_theme()

        self.setWindowTitle(title)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowCloseButtonHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.MSWindowsFixedSizeDialogHint
        )
        self.setMinimumDuration(0)
        self.setStyleSheet(get_progress_dialog_stylesheet(is_light))
        self.setAutoClose(True)
        self.setAutoReset(False)
        self.setMinimumWidth(min_width)
        self.setMinimumHeight(min_height)

    def showEvent(self, event):
        super().showEvent(event)
        center_on_parent_or_screen(self)


def setup_pin_visibility_toggle(line_edit: QLineEdit):
    """Add a clickable visibility toggle (eye / eye-off icon) inside a password QLineEdit."""
    colors = get_theme_tokens(prefers_light_theme())
    eye_icon = tint_icon("eye.svg", colors["text_muted"], size=16)
    eye_off_icon = tint_icon("eye_off.svg", colors["text_muted"], size=16)

    action = line_edit.addAction(eye_icon, QLineEdit.ActionPosition.TrailingPosition)
    action.setToolTip("Show PIN")

    def _toggle():
        if line_edit.echoMode() == QLineEdit.EchoMode.Password:
            line_edit.setEchoMode(QLineEdit.EchoMode.Normal)
            action.setIcon(eye_off_icon)
            action.setToolTip("Hide PIN")
        else:
            line_edit.setEchoMode(QLineEdit.EchoMode.Password)
            action.setIcon(eye_icon)
            action.setToolTip("Show PIN")

    action.triggered.connect(_toggle)
    return action


class BleChangePinDialog(QDialog):
    """Grouped Apple HIG dialog for changing the BLE PIN."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._old_pin = ""
        self._new_pin = ""

        is_light = prefers_light_theme()
        colors = get_theme_tokens(is_light)

        self.setWindowTitle("Change BLE PIN")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowCloseButtonHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.MSWindowsFixedSizeDialogHint
        )
        self.setMinimumWidth(350)

        headline = QLabel("Change BLE PIN")
        headline.setStyleSheet(
            f"color:{colors['text_primary']}; font-size: 12pt; font-weight: 700; letter-spacing: -0.2px;"
        )

        info_lbl = QLabel("Enter current and new 6-digit PIN.")
        info_lbl.setObjectName("infoLabel")
        info_lbl.setWordWrap(True)
        info_lbl.setStyleSheet(f"color:{colors['text_muted']}; font-size: 9pt;")
        self.info_label = info_lbl

        card = InsetGroupedCard()
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(14, 12, 14, 12)
        card_layout.setSpacing(10)

        self.old_pin_input = QLineEdit()
        self.old_pin_input.setPlaceholderText("Current PIN")
        self.old_pin_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.old_pin_input.setFixedHeight(34)
        self.old_pin_toggle = setup_pin_visibility_toggle(self.old_pin_input)

        self.new_pin_input = QLineEdit()
        self.new_pin_input.setPlaceholderText("New PIN")
        self.new_pin_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.new_pin_input.setFixedHeight(34)
        self.new_pin_toggle = setup_pin_visibility_toggle(self.new_pin_input)

        card_layout.addWidget(self.old_pin_input)
        card_layout.addWidget(self.new_pin_input)

        change_btn = CenteredPushButton("Change")
        change_btn.setObjectName("yesBtn")
        change_btn.setFixedHeight(30)
        change_btn.setMinimumWidth(76)
        change_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        cancel_btn = CenteredPushButton("Cancel")
        cancel_btn.setObjectName("noBtn")
        cancel_btn.setFixedHeight(30)
        cancel_btn.setMinimumWidth(68)
        cancel_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        def _accept():
            old = self.old_pin_input.text().strip()
            new = self.new_pin_input.text().strip()
            if not old or not new:
                return
            self._old_pin = old
            self._new_pin = new
            self.accept()

        change_btn.clicked.connect(_accept)
        cancel_btn.clicked.connect(self.reject)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(change_btn)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 18)
        root.setSpacing(8)
        root.addWidget(headline)
        root.addWidget(info_lbl)
        root.addWidget(card)
        root.addSpacing(2)
        root.addLayout(btn_row)

        self.setStyleSheet(get_dialog_stylesheet(is_light))
        self.adjustSize()
        self.setFixedSize(self.size())

    def showEvent(self, event):
        super().showEvent(event)
        center_on_parent_or_screen(self)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            event.accept()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event):
        self._old_pin = ""
        self._new_pin = ""
        self.reject()
        event.accept()

    @property
    def old_pin(self) -> str:
        return self._old_pin

    @property
    def new_pin(self) -> str:
        return self._new_pin


class CustomApiKeyDialog(QDialog):
    """Apple HIG sheet dialog for setting a user-defined custom API key."""

    def __init__(self, parent=None, current_key: str = ""):
        super().__init__(parent)
        self._accepted = False
        self._custom_key = ""

        is_light = prefers_light_theme()
        colors = get_theme_tokens(is_light)

        self.setWindowTitle("Custom API Key")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowCloseButtonHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.MSWindowsFixedSizeDialogHint
        )
        self.setMinimumWidth(380)

        headline = QLabel("Custom API Key")
        headline.setStyleSheet(
            f"color:{colors['text_primary']}; font-size: 12pt; font-weight: 700; letter-spacing: -0.2px;"
        )

        info_lbl = QLabel(f"Enter a {CUSTOM_API_KEY_MIN_LEN}–{CUSTOM_API_KEY_MAX_LEN} character secret key.")
        info_lbl.setObjectName("infoLabel")
        info_lbl.setWordWrap(True)
        info_lbl.setStyleSheet(f"color:{colors['text_muted']}; font-size: 9pt;")
        self.info_label = info_lbl

        card = InsetGroupedCard()
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(14, 12, 14, 12)
        card_layout.setSpacing(8)

        input_header = QHBoxLayout()
        lbl_key = QLabel("Secret Key")
        lbl_key.setStyleSheet(f"color:{colors['text_secondary']}; font-size: 8.5pt; font-weight: 600;")
        self.char_count_lbl = QLabel(f"0 / {CUSTOM_API_KEY_MAX_LEN}")
        self.char_count_lbl.setStyleSheet(
            f"color:{colors['text_muted']}; font-family: {colors['mono_family']}; font-size: 8pt;"
        )
        input_header.addWidget(lbl_key)
        input_header.addStretch()
        input_header.addWidget(self.char_count_lbl)
        card_layout.addLayout(input_header)

        self.key_input = QLineEdit()
        self.key_input.setPlaceholderText(f"Enter custom key ({CUSTOM_API_KEY_MIN_LEN}–{CUSTOM_API_KEY_MAX_LEN} characters)")
        self.key_input.setMaxLength(CUSTOM_API_KEY_MAX_LEN)
        self.key_input.setFixedHeight(34)
        self.key_input.textChanged.connect(lambda t: self.char_count_lbl.setText(f"{len(t.strip())} / {CUSTOM_API_KEY_MAX_LEN}"))
        card_layout.addWidget(self.key_input)

        self.error_lbl = QLabel("")
        self.error_lbl.setStyleSheet(f"color: {colors['danger_text']}; font-size: 8.5pt; font-weight: 600;")
        self.error_lbl.setWordWrap(True)
        self.error_lbl.hide()
        card_layout.addWidget(self.error_lbl)

        save_btn = CenteredPushButton("Save Key")
        save_btn.setObjectName("saveBtn")
        save_btn.setFixedHeight(30)
        save_btn.setMinimumWidth(82)
        save_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        cancel_btn = CenteredPushButton("Cancel")
        cancel_btn.setObjectName("cancelBtn")
        cancel_btn.setFixedHeight(30)
        cancel_btn.setMinimumWidth(68)
        cancel_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        from security import validate_custom_api_key

        def _on_save():
            val = self.key_input.text().strip()
            try:
                validate_custom_api_key(val)
            except ValueError as e:
                self.error_lbl.setText(str(e))
                self.error_lbl.show()
                return
            self._custom_key = val
            self._accepted = True
            self.accept()

        save_btn.clicked.connect(_on_save)
        cancel_btn.clicked.connect(self.reject)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(save_btn)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 18)
        root.setSpacing(8)
        root.addWidget(headline)
        root.addWidget(info_lbl)
        root.addWidget(card)
        root.addSpacing(2)
        root.addLayout(btn_row)

        self.setStyleSheet(get_dialog_stylesheet(is_light))
        self.adjustSize()
        self.setFixedSize(self.size())

    def showEvent(self, event):
        super().showEvent(event)
        center_on_parent_or_screen(self)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            event.accept()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event):
        self._accepted = False
        self.reject()
        event.accept()

    @property
    def is_accepted(self) -> bool:
        return self._accepted

    @property
    def custom_key(self) -> str:
        return self._custom_key


class SettingsDialog(QDialog):
    """
    Apple System Settings-inspired dialog with inset grouped sections:
    1. Appearance (Auto / Light / Dark live theme switcher).
    2. API Authentication (primary 256-bit credential + custom merchant key row).
    3. Web Access & CORS Policy (animated segmented control + origins list).
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        from config import config

        self.config = config
        self._is_light = prefers_light_theme()
        colors = get_theme_tokens(self._is_light)

        self.setWindowTitle("Settings")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowCloseButtonHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.MSWindowsFixedSizeDialogHint
        )
        self.setFixedWidth(440)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 18)
        root.setSpacing(8)

        self.headline = QLabel("Settings")
        root.addWidget(self.headline)

        # ── 0. APPEARANCE SECTION ──
        theme_card = InsetGroupedCard()
        theme_layout = QHBoxLayout(theme_card)
        theme_layout.setContentsMargins(14, 8, 14, 8)
        theme_layout.setSpacing(10)

        self._theme_lbl = QLabel("Appearance")
        theme_layout.addWidget(self._theme_lbl)
        theme_layout.addStretch()

        self.theme_segmented = SwiftSegmentedControl(["Auto", "Light", "Dark"])
        self.theme_segmented.set_theme(self._is_light)
        self.theme_segmented.setFixedWidth(186)
        mode_map = {"auto": 0, "light": 1, "dark": 2}
        self.theme_segmented.setCurrentIndex(mode_map.get(getattr(self.config, "theme_mode", "auto"), 0), animate=False)
        self.theme_segmented.currentIndexChanged.connect(self._on_theme_segmented_changed)
        theme_layout.addWidget(self.theme_segmented)
        root.addWidget(theme_card)

        # ── 1. API AUTHENTICATION SECTION ──
        root.addWidget(make_section_header("API Authentication"))

        auth_card = InsetGroupedCard()
        auth_layout = QVBoxLayout(auth_card)
        auth_layout.setContentsMargins(14, 10, 14, 10)
        auth_layout.setSpacing(8)

        key_header_row = QHBoxLayout()
        key_header_row.setSpacing(8)
        self._key_section_lbl = QLabel("API Key")
        key_header_row.addWidget(self._key_section_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        key_header_row.addStretch()

        self.key_badge = DotBadgeLabel()
        self.key_badge.setObjectName("keyBadge")
        key_header_row.addWidget(self.key_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        auth_layout.addLayout(key_header_row)

        key_primary_row = QHBoxLayout()
        key_primary_row.setSpacing(8)

        self.btn_copy_key = CenteredPushButton("Copy Key")
        self.btn_copy_key.setObjectName("tonalActionBtn")
        self.btn_copy_key.setFixedHeight(30)
        self.btn_copy_key.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_copy_key.setIcon(tint_icon("icons/content_copy.svg", colors["text_secondary"], size=15))
        self.btn_copy_key.setIconSize(QSize(15, 15))
        self.btn_copy_key.clicked.connect(self._copy_key)
        key_primary_row.addWidget(self.btn_copy_key, 1)

        self.btn_regenerate_key = CenteredPushButton("Regenerate Key")
        self.btn_regenerate_key.setObjectName("actionBtn")
        self.btn_regenerate_key.setFixedHeight(30)
        self.btn_regenerate_key.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_regenerate_key.setIcon(tint_icon("icons/refresh.svg", colors["text_secondary"], size=15))
        self.btn_regenerate_key.setIconSize(QSize(15, 15))
        self.btn_regenerate_key.clicked.connect(self._regenerate_key)
        key_primary_row.addWidget(self.btn_regenerate_key, 1)

        auth_layout.addLayout(key_primary_row)
        root.addWidget(auth_card)

        # Lower-hierarchy custom key inset grouped card
        legacy_card = InsetGroupedCard(object_name="legacyCard")
        legacy_layout = QVBoxLayout(legacy_card)
        legacy_layout.setContentsMargins(14, 10, 14, 10)
        legacy_layout.setSpacing(6)

        self._legacy_title = QLabel("Third-Party Integrations")
        legacy_layout.addWidget(self._legacy_title)

        self._legacy_desc = QLabel("Optional fixed key (default: auto-generated 256-bit).")
        self._legacy_desc.setWordWrap(True)
        legacy_layout.addWidget(self._legacy_desc)

        legacy_btn_row = QHBoxLayout()
        legacy_btn_row.setSpacing(8)

        self.btn_set_custom_key = CenteredPushButton("Set Custom Key…")
        self.btn_set_custom_key.setObjectName("subtleActionBtn")
        self.btn_set_custom_key.setIcon(tint_icon("icons/key.svg", colors["text_secondary"], size=14))
        self.btn_set_custom_key.setIconSize(QSize(14, 14))
        self.btn_set_custom_key.setToolTip("Configure a custom secret key for third-party integrations")
        self.btn_set_custom_key.setFixedHeight(30)
        self.btn_set_custom_key.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_set_custom_key.clicked.connect(self._set_custom_key)
        legacy_btn_row.addWidget(self.btn_set_custom_key)

        self.btn_revert_auto_key = CenteredPushButton("Revert to Auto Key")
        self.btn_revert_auto_key.setObjectName("subtleActionBtn")
        self.btn_revert_auto_key.setIcon(tint_icon("icons/refresh.svg", colors["text_secondary"], size=14))
        self.btn_revert_auto_key.setIconSize(QSize(14, 14))
        self.btn_revert_auto_key.setFixedHeight(30)
        self.btn_revert_auto_key.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_revert_auto_key.clicked.connect(self._revert_to_auto_key)
        legacy_btn_row.addWidget(self.btn_revert_auto_key)
        legacy_btn_row.addStretch()

        legacy_layout.addLayout(legacy_btn_row)
        root.addWidget(legacy_card)

        # ── 2. WEB ACCESS & CORS SECTION ──
        root.addWidget(make_section_header("Web Access & CORS Policy"))

        cors_card = InsetGroupedCard()
        cors_layout = QVBoxLayout(cors_card)
        cors_layout.setContentsMargins(14, 10, 14, 12)
        cors_layout.setSpacing(8)

        policy_row = QHBoxLayout()
        policy_row.setSpacing(10)
        self._policy_lbl = QLabel("Origin Policy")
        policy_row.addWidget(self._policy_lbl)
        policy_row.addStretch()

        self.cors_segmented = SwiftSegmentedControl(["Allowlist", "Allow All"])
        self.cors_segmented.set_theme(self._is_light)
        self.cors_segmented.setFixedWidth(186)
        policy_row.addWidget(self.cors_segmented)
        cors_layout.addLayout(policy_row)

        current_mode = self.config.cors_mode
        self.cors_segmented.setCurrentIndex(1 if current_mode == "allow_all" else 0, animate=False)
        self.cors_segmented.currentIndexChanged.connect(self._on_cors_segmented_changed)

        cors_layout.addWidget(make_hairline_divider())

        add_origin_row = QHBoxLayout()
        add_origin_row.setSpacing(8)
        self.new_origin_input = QLineEdit()
        self.new_origin_input.setPlaceholderText("https://pos.example.com")
        self.new_origin_input.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.new_origin_input.setFixedHeight(34)
        self.new_origin_input.textChanged.connect(lambda _: self.cors_error_lbl.hide())
        self.new_origin_input.returnPressed.connect(self._add_origin)
        add_origin_row.addWidget(self.new_origin_input, 1)

        self.btn_add_origin = CenteredPushButton("Add")
        self.btn_add_origin.setObjectName("tonalActionBtn")
        self.btn_add_origin.setFixedHeight(30)
        self.btn_add_origin.setMinimumWidth(64)
        self.btn_add_origin.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_add_origin.clicked.connect(self._add_origin)
        add_origin_row.addWidget(self.btn_add_origin)
        cors_layout.addLayout(add_origin_row)

        self.cors_error_lbl = QLabel("")
        self.cors_error_lbl.setStyleSheet(f"color: {colors['danger_text']}; font-size: 8.5pt; font-weight: 600;")
        self.cors_error_lbl.setWordWrap(True)
        self.cors_error_lbl.hide()
        cors_layout.addWidget(self.cors_error_lbl)

        self.origins_list = QListWidget()
        self.origins_list.setUniformItemSizes(True)
        self.origins_list.setItemDelegate(CompactItemDelegate(28, self.origins_list))
        self.origins_list.setMinimumHeight(68)
        self.origins_list.setMaximumHeight(92)
        defaults = {o.lower() for o in self.config.default_cors_origins}
        for origin in self.config.cors_allowed_origins:
            item = QListWidgetItem(origin)
            if origin.lower() in defaults:
                # Bundled default: always allowed and updated with the app, so not removable.
                item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                item.setToolTip("Built-in site, updated with the app")
            self.origins_list.addItem(item)
        cors_layout.addWidget(self.origins_list)

        remove_row = QHBoxLayout()
        remove_row.setSpacing(8)
        remove_row.addStretch()
        self.btn_remove_origin = CenteredPushButton("Remove Selected")
        self.btn_remove_origin.setObjectName("actionBtn")
        self.btn_remove_origin.setFixedHeight(30)
        self.btn_remove_origin.setMinimumWidth(124)
        self.btn_remove_origin.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_remove_origin.clicked.connect(self._remove_origin)
        remove_row.addWidget(self.btn_remove_origin)
        cors_layout.addLayout(remove_row)

        root.addWidget(cors_card)

        self._on_cors_mode_changed(self.cors_segmented.currentIndex() == 0)

        # Bottom action bar
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch()

        self.btn_cancel = CenteredPushButton("Cancel")
        self.btn_cancel.setObjectName("cancelBtn")
        self.btn_cancel.setFixedHeight(30)
        self.btn_cancel.setMinimumWidth(72)
        self.btn_cancel.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(self.btn_cancel)

        self.btn_save = CenteredPushButton("Save Changes")
        self.btn_save.setObjectName("saveBtn")
        self.btn_save.setFixedHeight(30)
        self.btn_save.setMinimumWidth(104)
        self.btn_save.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_save.clicked.connect(self._save_and_close)
        btn_row.addWidget(self.btn_save)
        root.addSpacing(4)
        root.addLayout(btn_row)

        self._apply_theme_styles()
        self.adjustSize()

    def showEvent(self, event):
        super().showEvent(event)
        center_on_parent_or_screen(self)

    def _apply_theme_styles(self):
        colors = get_theme_tokens(self._is_light)
        self.setStyleSheet(get_dialog_stylesheet(self._is_light))
        self.headline.setStyleSheet(
            f"color:{colors['text_primary']}; font-size: 13.5pt; font-weight: 700; letter-spacing: -0.25px;"
        )
        self._theme_lbl.setStyleSheet(f"color:{colors['text_primary']}; font-size: 9.5pt; font-weight: 600;")
        self._key_section_lbl.setStyleSheet(f"color:{colors['text_primary']}; font-size: 10pt; font-weight: 600;")
        self._legacy_title.setStyleSheet(f"color:{colors['text_primary']}; font-size: 9.5pt; font-weight: 600;")
        self._legacy_desc.setStyleSheet(f"color:{colors['text_muted']}; font-size: 8.5pt;")
        self._policy_lbl.setStyleSheet(f"color:{colors['text_primary']}; font-size: 9.5pt; font-weight: 600;")
        self.cors_error_lbl.setStyleSheet(f"color: {colors['danger_text']}; font-size: 8.5pt; font-weight: 600;")
        self.theme_segmented.set_theme(self._is_light)
        self.cors_segmented.set_theme(self._is_light)
        self.btn_copy_key.setIcon(tint_icon("icons/content_copy.svg", colors["text_secondary"], size=16))
        self.btn_copy_key.setIconSize(QSize(16, 16))
        self.btn_regenerate_key.setIcon(tint_icon("icons/refresh.svg", colors["text_secondary"], size=16))
        self.btn_regenerate_key.setIconSize(QSize(16, 16))
        self.btn_set_custom_key.setIcon(tint_icon("icons/key.svg", colors["text_secondary"], size=14))
        self.btn_set_custom_key.setIconSize(QSize(14, 14))
        self.btn_revert_auto_key.setIcon(tint_icon("icons/refresh.svg", colors["text_secondary"], size=14))
        self.btn_revert_auto_key.setIconSize(QSize(14, 14))
        self._update_key_badge()

    def _on_theme_segmented_changed(self, idx: int):
        mode = ["auto", "light", "dark"][max(0, min(2, idx))]
        if hasattr(self.config, "set_theme_mode"):
            self.config.set_theme_mode(mode)
        self._is_light = prefers_light_theme()
        self._apply_theme_styles()
        parent = self.parent()
        if parent is not None and hasattr(parent, "apply_theme"):
            parent.apply_theme()

    def _on_cors_segmented_changed(self, idx: int):
        self._on_cors_mode_changed(idx == 0)

    def _update_key_badge(self):
        colors = get_theme_tokens(self._is_light)
        is_custom = getattr(self.config, "is_custom_api_key", False)
        if hasattr(self, "btn_revert_auto_key"):
            self.btn_revert_auto_key.setVisible(is_custom)
        if is_custom:
            self.key_badge.setText("Active Key: Custom Merchant Key")
            self.key_badge.set_dot_color(str(colors["success_text"]))
            self.key_badge.setStyleSheet(
                f"color: {colors['success_text']}; font-size: 8pt; font-weight: 600; "
                f"background-color: {colors['success_bg']}; "
                f"border: 1px solid {colors['success_border']}; "
                f"border-radius: 10px; padding: 3px 10px 3px 20px;"
            )
        else:
            self.key_badge.setText("Active Key: Auto-Generated (256-bit)")
            self.key_badge.set_dot_color(str(colors["accent_tint_text"]))
            self.key_badge.setStyleSheet(
                f"color: {colors['accent_tint_text']}; font-size: 8pt; font-weight: 600; "
                f"background-color: {colors['accent_tint_bg']}; "
                f"border: 1px solid {colors['accent_tint_border']}; "
                f"border-radius: 10px; padding: 3px 10px 3px 20px;"
            )

    @staticmethod
    def _flash_button_text(button, text: str, restore: str, ms: int = 2000) -> None:
        """Show *text* on *button*, then *restore* it. The timer is the button's child, so it
        dies with the dialog and can never fire into a deleted widget."""
        button.setText(text)
        timer = QTimer(button)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda: button.setText(restore))
        timer.timeout.connect(timer.deleteLater)
        timer.start(ms)

    def _apply_key_change(self, change, button, done_text: str, restore: str) -> None:
        """Run a key change; report failure on the button instead of raising into Qt."""
        try:
            change()
        except Exception:
            logger.exception("API key change failed")
            self._flash_button_text(button, "Key Update Failed", restore, 3000)
            return
        self._update_key_badge()
        self._flash_button_text(button, done_text, restore)

    def _revert_to_auto_key(self):
        prompt = ModernPromptDialog(
            parent=self,
            title="Revert to Auto Key",
            headline_text="Revert to Auto Key",
            info_text="Restore an auto-generated 256-bit API key.",
            yes_text="Revert Key",
            no_text="Cancel",
        )
        prompt.exec()
        if not prompt.is_accepted:
            return

        self._apply_key_change(
            self.config.regenerate_api_key, self.btn_revert_auto_key, "Key Restored!", "Revert to Auto Key"
        )

    def _regenerate_key(self):
        prompt = ModernPromptDialog(
            parent=self,
            title="Regenerate API Key",
            headline_text="Regenerate API Key",
            info_text="Replace active key and reconnect apps.",
            yes_text="Regenerate",
            no_text="Cancel",
        )
        prompt.exec()
        if not prompt.is_accepted:
            return

        self._apply_key_change(
            self.config.regenerate_api_key, self.btn_regenerate_key, "Key Regenerated!", "Regenerate Key"
        )

    def _set_custom_key(self):
        dlg = CustomApiKeyDialog(self)
        dlg.exec()
        if not (dlg.is_accepted and dlg.custom_key):
            return

        prompt = ModernPromptDialog(
            parent=self,
            title="Custom API Key",
            headline_text="Apply Custom Key",
            info_text="Apply custom key and reconnect apps.",
            yes_text="Apply",
            no_text="Cancel",
        )
        prompt.exec()
        if not prompt.is_accepted:
            return

        custom_key = dlg.custom_key
        self._apply_key_change(
            lambda: self.config.set_custom_api_key(custom_key), self.btn_set_custom_key, "Key Saved!", "Set Custom Key…"
        )

    def _on_cors_mode_changed(self, is_allowlist_checked: bool):
        self.origins_list.setEnabled(is_allowlist_checked)
        self.new_origin_input.setEnabled(is_allowlist_checked)
        self.btn_add_origin.setEnabled(is_allowlist_checked)
        self.btn_remove_origin.setEnabled(is_allowlist_checked)

    def _copy_key(self):
        clipboard = QGuiApplication.clipboard()
        if clipboard:
            clipboard.setText(self.config.api_key or "")
            self._flash_button_text(self.btn_copy_key, "Copied", "Copy Key")

    def _persist_cors_from_ui(self):
        mode = "allow_all" if self.cors_segmented.currentIndex() == 1 else "allowlist"
        origins = [self.origins_list.item(i).text() for i in range(self.origins_list.count())]
        self.config.set_cors_settings(mode, origins)

    def _add_origin(self):
        from urllib.parse import urlparse

        new_org = self.new_origin_input.text().strip().rstrip("/")
        if not new_org:
            self.cors_error_lbl.setText("Enter an origin, e.g. https://pos.example.com")
            self.cors_error_lbl.show()
            return
        parsed = urlparse(new_org)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            self.cors_error_lbl.setText("Use http:// or https:// with a valid host.")
            self.cors_error_lbl.show()
            return
        for i in range(self.origins_list.count()):
            if self.origins_list.item(i).text() == new_org:
                self.cors_error_lbl.setText("Origin already in allowlist.")
                self.cors_error_lbl.show()
                return

        self.cors_error_lbl.hide()
        prompt = ModernPromptDialog(
            parent=self,
            title="Add Origin",
            headline_text="Add Origin",
            info_text=f"Allow {elide_middle(new_org, 30)}.",
            yes_text="Add",
            no_text="Cancel",
        )
        prompt.exec()
        if not prompt.is_accepted:
            return

        self.origins_list.addItem(new_org)
        self.new_origin_input.clear()
        self._persist_cors_from_ui()

    def _remove_origin(self):
        selected = self.origins_list.selectedItems()
        if not selected:
            return
        labels = ", ".join(item.text() for item in selected[:3])
        if len(selected) > 3:
            labels += f" (+{len(selected) - 3} more)"
        prompt = ModernPromptDialog(
            parent=self,
            title="Remove Origin",
            headline_text="Remove Origin",
            info_text=f"Remove {elide_middle(labels, 28)}.",
            yes_text="Remove",
            no_text="Cancel",
        )
        prompt.exec()
        if not prompt.is_accepted:
            return

        for item in selected:
            self.origins_list.takeItem(self.origins_list.row(item))
        self._persist_cors_from_ui()

    def _save_and_close(self):
        prompt = ModernPromptDialog(
            parent=self,
            title="Save Settings",
            headline_text="Save Origin Policy",
            info_text="Save updated CORS origins.",
            yes_text="Save",
            no_text="Cancel",
        )
        prompt.exec()
        if not prompt.is_accepted:
            return

        self._persist_cors_from_ui()
        self.accept()

"""Custom Fluent Design widgets for DeckBridge."""

from __future__ import annotations

import math
import time
from collections.abc import Callable

from PyQt6.QtCore import QEasingCurve, QEvent, QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient, QTransform
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QLabel, QPushButton, QWidget
from qfluentwidgets import CaptionLabel, IconWidget, ScrollArea, SwitchButton, isDarkTheme
from qfluentwidgets import FluentIcon as FIF

from deckbridge.core.i18n import tr
from deckbridge.gui.theme import close_steam_button_stylesheet


def format_file_size(bytes_size: int) -> str:
    """Formats file size in human-readable binary units."""
    if bytes_size >= 1024**3:
        return f"{bytes_size / (1024**3):.1f} GB"
    if bytes_size >= 1024**2:
        return f"{bytes_size / (1024**2):.1f} MB"
    if bytes_size >= 1024:
        return f"{bytes_size / 1024:.0f} KB"
    return f"{bytes_size} B"


def configure_smooth_scroll(scroll_area: ScrollArea) -> None:
    """
    Configures smooth scrolling cleanly using public QFluentWidgets APIs
    without monkey-patching private internal scroll queues.
    """
    delegate = getattr(scroll_area, "scrollDelagate", None) or getattr(
        scroll_area, "delegate", None
    )
    if delegate:
        if hasattr(delegate, "useAni"):
            delegate.useAni = True
        vbar = getattr(delegate, "vScrollBar", None)
        if vbar is not None:
            if hasattr(vbar, "setScrollAnimation"):
                vbar.setScrollAnimation(duration=180, easing=QEasingCurve.Type.OutCubic)
            if hasattr(vbar, "setSingleStep"):
                vbar.setSingleStep(24)

    vbar_std = scroll_area.verticalScrollBar()
    if vbar_std is not None:
        vbar_std.setSingleStep(24)


class CloseSteamButton(QPushButton):
    """Danger-styled Close Steam button with guaranteed icon/label spacing."""

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(235, 40)

        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(14, 0, 14, 0)
        self._layout.setSpacing(8)
        self._layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.icon_widget = IconWidget(FIF.CLOSE, self)
        self.icon_widget.setFixedSize(14, 14)
        self.icon_widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        self.lbl_text = QLabel(text, self)
        self.lbl_text.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        self._layout.addWidget(self.icon_widget)
        self._layout.addWidget(self.lbl_text)
        self.apply_theme()

    def apply_theme(self) -> None:
        self.setStyleSheet(close_steam_button_stylesheet())

    def setText(self, text: str | None) -> None:
        self.lbl_text.setText(text or "")

    def text(self) -> str:
        return self.lbl_text.text()


class SteamStatusDot(QWidget):
    """TitleBar indicator showing Steam state (green ready, red running, pulsing active)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)  # type: ignore[arg-type]
        self.setFixedSize(32, 32)
        self._is_running = False
        self._is_pulsing = False
        self._pulse_phase = 0.0
        self._pulse_start_time = 0.0
        self._pending_stop = False
        self.clicked_callback: Callable[[], None] | None = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(tr("steam_dot_ready"))

        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(25)
        self._pulse_timer.timeout.connect(self._on_pulse_tick)

        self._stop_timer = QTimer(self)
        self._stop_timer.setSingleShot(True)
        self._stop_timer.timeout.connect(self._on_delayed_stop_pulse)

    def _on_pulse_tick(self) -> None:
        self._pulse_phase = (self._pulse_phase + 0.08) % (2 * math.pi)
        self.update()

    def set_pulsing(self, pulsing: bool, delayed: bool = False) -> None:
        if pulsing:
            self._pulse_start_time = time.monotonic()
            self._pending_stop = False
            self._stop_timer.stop()
            if not self._is_pulsing:
                self._is_pulsing = True
                self.setToolTip(tr("steam_dot_scanning"))
                if self.isVisible() and not self._pulse_timer.isActive():
                    self._pulse_timer.start()
                self.update()
        else:
            if delayed:
                elapsed = time.monotonic() - self._pulse_start_time
                if elapsed < 0.8:
                    self._pending_stop = True
                    remaining_ms = int(max(50, (0.8 - elapsed) * 1000))
                    self._stop_timer.start(remaining_ms)
                    return
            self._stop_pulse()

    def _on_delayed_stop_pulse(self) -> None:
        if self._pending_stop:
            self._stop_pulse()

    def _stop_pulse(self) -> None:
        self._pending_stop = False
        self._stop_timer.stop()
        if self._is_pulsing:
            self._is_pulsing = False
            if self._pulse_timer.isActive():
                self._pulse_timer.stop()
            self.setToolTip(
                tr("steam_dot_running") if self._is_running else tr("steam_dot_ready")
            )
            self.update()

    def set_running_state(self, is_running: bool) -> None:
        self._is_running = is_running
        if not self._is_pulsing:
            self.setToolTip(tr("steam_dot_running") if is_running else tr("steam_dot_ready"))
        self.update()

    def hideEvent(self, event) -> None:
        if self._pulse_timer.isActive():
            self._pulse_timer.stop()
        super().hideEvent(event)

    def showEvent(self, event) -> None:
        if self._is_pulsing and not self._pulse_timer.isActive():
            self._pulse_timer.start()
        super().showEvent(event)

    def mousePressEvent(self, event) -> None:
        if self.clicked_callback:
            self.clicked_callback()
        super().mousePressEvent(event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        painter.setPen(Qt.PenStyle.NoPen)

        if self._is_pulsing:
            pulse_val = (math.sin(self._pulse_phase) + 1.0) / 2.0
            glow_alpha = int(40 + 75 * pulse_val)
            glow_radius = 8.0 + 4.0 * pulse_val
            painter.setBrush(QColor(76, 175, 80, glow_alpha))
            painter.drawEllipse(QPointF(cx, cy), glow_radius, glow_radius)
            painter.setBrush(QColor("#81c784"))
            painter.drawEllipse(QPointF(cx, cy), 4.5, 4.5)
        elif self._is_running:
            painter.setBrush(QColor(239, 83, 80, 45))
            painter.drawEllipse(QPointF(cx, cy), 8.0, 8.0)
            painter.setBrush(QColor("#ff5252"))
            painter.drawEllipse(QPointF(cx, cy), 4.0, 4.0)
        else:
            painter.setBrush(QColor(76, 175, 80, 45))
            painter.drawEllipse(QPointF(cx, cy), 8.0, 8.0)
            painter.setBrush(QColor("#4caf50" if not isDarkTheme() else "#81c784"))
            painter.drawEllipse(QPointF(cx, cy), 4.0, 4.0)


class DraggableSwitchButton(SwitchButton):
    """Fluent ToggleSwitch supporting both pointer dragging and click-to-toggle."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent=parent)
        self._drag_start_x = 0.0
        self._initial_slider_x = 5.0
        self._is_dragging = False
        self.indicator.installEventFilter(self)

    def eventFilter(self, obj, e: QEvent) -> bool:
        if not self.isEnabled():
            return super().eventFilter(obj, e)

        if obj in (self, self.indicator):
            if (
                e.type() == QEvent.Type.MouseButtonPress
                and e.button() == Qt.MouseButton.LeftButton
            ):
                self._drag_start_x = e.globalPosition().x()
                self._initial_slider_x = float(self.indicator.sliderX)
                self._is_dragging = False
                self.indicator.slideAni.stop()
                self.indicator.setDown(True)
                return True
            if (
                e.type() == QEvent.Type.MouseMove
                and (e.buttons() & Qt.MouseButton.LeftButton)
            ):
                dx = e.globalPosition().x() - self._drag_start_x
                if abs(dx) >= 3 or self._is_dragging:
                    self._is_dragging = True
                    new_x = max(5.0, min(25.0, self._initial_slider_x + dx))
                    self.indicator.setSliderX(new_x)
                    return True
            if (
                e.type() == QEvent.Type.MouseButtonRelease
                and e.button() == Qt.MouseButton.LeftButton
            ):
                self.indicator.setDown(False)
                if self._is_dragging:
                    self._is_dragging = False
                    target = self.indicator.sliderX >= 15.0
                    if target != self.isChecked():
                        self.setChecked(target)
                    else:
                        self.indicator.slideAni.setEndValue(25 if target else 5)
                        self.indicator.slideAni.start()
                    return True
                self.toggleChecked()
                return True

        return super().eventFilter(obj, e)


class TiltPosterLabel(CaptionLabel):
    """Vertical 2:3 game poster thumbnail with subtle 3D tilt hover effect."""

    clicked = pyqtSignal()  # type: ignore[call-arg]

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(80, 120)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pixmap: QPixmap | None = None
        self._text = ""

        self._rot_x = 0.0
        self._rot_y = 0.0
        self._scale = 1.0
        self._target_rot_x = 0.0
        self._target_rot_y = 0.0
        self._target_scale = 1.0
        self._norm_x = 0.0
        self._norm_y = 0.0
        self._is_hovered = False

        self._timer = QTimer(self)
        hz = 60
        screen = QApplication.primaryScreen()
        if screen is not None:
            try:
                hz = max(60, min(240, int(round(screen.refreshRate()))))
            except Exception:
                hz = 60
        self._timer.setInterval(max(5, int(1000.0 / hz)))
        self._timer.timeout.connect(self._on_tick)

    def setPixmap(self, pixmap: QPixmap) -> None:
        self._pixmap = pixmap
        super().setPixmap(pixmap)
        self.update()

    def setText(self, text: str | None) -> None:
        self._text = text or ""
        super().setText(self._text)
        self.update()

    def enterEvent(self, event) -> None:
        self._is_hovered = True
        self._target_scale = 1.04
        if not self._timer.isActive():
            self._timer.start()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._is_hovered = False
        self._target_rot_x = 0.0
        self._target_rot_y = 0.0
        self._target_scale = 1.0
        self._norm_x = 0.0
        self._norm_y = 0.0
        if not self._timer.isActive():
            self._timer.start()
        super().leaveEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if not self._is_hovered:
            self._is_hovered = True
            self._target_scale = 1.04

        pos = event.position()
        w, h = max(1.0, float(self.width())), max(1.0, float(self.height()))
        self._norm_x = max(-1.0, min(1.0, (pos.x() - w / 2.0) / (w / 2.0)))
        self._norm_y = max(-1.0, min(1.0, (pos.y() - h / 2.0) / (h / 2.0)))

        max_tilt = 8.0
        self._target_rot_y = self._norm_x * max_tilt
        self._target_rot_x = -self._norm_y * max_tilt

        if not self._timer.isActive():
            self._timer.start()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def hideEvent(self, event) -> None:
        if self._timer.isActive():
            self._timer.stop()
        super().hideEvent(event)

    def _on_tick(self) -> None:
        easing = 0.22
        self._rot_x += (self._target_rot_x - self._rot_x) * easing
        self._rot_y += (self._target_rot_y - self._rot_y) * easing
        self._scale += (self._target_scale - self._scale) * easing

        if (
            not self._is_hovered
            and abs(self._rot_x) < 0.02
            and abs(self._rot_y) < 0.02
            and abs(self._scale - 1.0) < 0.002
        ):
            self._rot_x = 0.0
            self._rot_y = 0.0
            self._scale = 1.0
            self._timer.stop()

        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
        )

        w, h = float(self.width()), float(self.height())
        card_w, card_h = 76.0, 116.0
        card_rect = QRectF(-card_w / 2.0, -card_h / 2.0, card_w, card_h)

        t = QTransform()
        t.translate(w / 2.0, h / 2.0)
        t.scale(self._scale, self._scale)
        perspective = 0.0010
        t.setMatrix(
            t.m11(),
            t.m12(),
            t.m13(),
            t.m21(),
            t.m22(),
            t.m23(),
            t.m31() - (self._rot_y * perspective),
            t.m32() + (self._rot_x * perspective),
            t.m33(),
        )
        t.rotate(self._rot_y, Qt.Axis.YAxis)
        t.rotate(self._rot_x, Qt.Axis.XAxis)
        painter.setTransform(t)

        if self._is_hovered or self._scale > 1.0 or abs(self._rot_x) > 0.5 or abs(self._rot_y) > 0.5:
            s_dx = self._rot_y * 0.20
            s_dy = 2.0 - self._rot_x * 0.20
            path_s1 = QPainterPath()
            path_s1.addRoundedRect(card_rect.translated(s_dx, s_dy + 1.0), 6.0, 6.0)
            painter.fillPath(path_s1, QColor(0, 0, 0, 45))
            path_s2 = QPainterPath()
            path_s2.addRoundedRect(card_rect.translated(s_dx * 0.5, s_dy), 6.0, 6.0)
            painter.fillPath(path_s2, QColor(0, 0, 0, 75))

        base_path = QPainterPath()
        base_path.addRoundedRect(card_rect, 6.0, 6.0)

        painter.save()
        painter.setClipPath(base_path)

        if self._pixmap and not self._pixmap.isNull():
            pw, ph = float(self._pixmap.width()), float(self._pixmap.height())
            if pw > 0 and ph > 0:
                target_ar = card_w / card_h
                src_ar = pw / ph
                if src_ar > target_ar:
                    crop_h = ph
                    crop_w = ph * target_ar
                    crop_x = (pw - crop_w) / 2.0
                    crop_y = 0.0
                else:
                    crop_w = pw
                    crop_h = pw / target_ar
                    crop_x = 0.0
                    crop_y = (ph - crop_h) / 2.0
                painter.drawPixmap(card_rect, self._pixmap, QRectF(crop_x, crop_y, crop_w, crop_h))
            else:
                painter.drawPixmap(card_rect, self._pixmap, QRectF(self._pixmap.rect()))
        else:
            placeholder_bg = QColor(36, 36, 44) if isDarkTheme() else QColor(232, 234, 240)
            placeholder_fg = QColor(255, 255, 255, 180) if isDarkTheme() else QColor(60, 60, 70, 200)
            painter.fillRect(card_rect, placeholder_bg)
            painter.setPen(placeholder_fg)
            font = painter.font()
            font.setPointSize(22)
            painter.setFont(font)
            painter.drawText(card_rect, Qt.AlignmentFlag.AlignCenter, self._text or "🎮")

        if self._is_hovered:
            gx = card_rect.left() + (self._norm_x + 1.0) * (card_w / 2.0)
            gy = card_rect.top() + (self._norm_y + 1.0) * (card_h / 2.0)
            radial = QRadialGradient(gx, gy, 70.0)
            radial.setColorAt(0.0, QColor(255, 255, 255, 65))
            radial.setColorAt(0.5, QColor(255, 255, 255, 20))
            radial.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.fillRect(card_rect, radial)

        painter.restore()

        if isDarkTheme():
            border_color = QColor(255, 255, 255, 70 if self._is_hovered else 30)
        else:
            border_color = QColor(0, 0, 0, 55 if self._is_hovered else 25)
        painter.setPen(QPen(border_color, 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(base_path)

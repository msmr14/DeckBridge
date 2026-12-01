"""Adaptive Dark/Light theme styling, Windows accent detection, and cover helpers."""

from __future__ import annotations

import logging
import os
import sys

from PIL import Image
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QPixmap
from qfluentwidgets import Theme, isDarkTheme, setTheme

logger = logging.getLogger("DeckBridge.GUI.Theme")

_ACCENT_COLOR_CACHE: dict[str, tuple[int, int, int] | None] = {}


def apply_app_theme(theme_name: str) -> None:
    """Applies 'Auto', 'Dark', or 'Light' Fluent theme safely."""
    norm = (theme_name or "Auto").strip().lower()
    if norm == "dark":
        setTheme(Theme.DARK)
    elif norm == "light":
        setTheme(Theme.LIGHT)
    else:
        setTheme(Theme.AUTO)


def get_windows_accent_color() -> QColor | None:
    """Retrieves the active Windows 11 accent color from Registry / DWM."""
    if sys.platform != "win32":
        return None

    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\Accent",
        ) as key:
            palette, _ = winreg.QueryValueEx(key, "AccentPalette")
            if len(palette) >= 16:
                r, g, b = palette[12:15]
                if r or g or b:
                    return QColor(r, g, b)
    except Exception:
        pass

    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\DWM") as key:
            val, _ = winreg.QueryValueEx(key, "AccentColor")
            r = val & 0xFF
            g = (val >> 8) & 0xFF
            b = (val >> 16) & 0xFF
            if r or g or b:
                return QColor(r, g, b)
    except Exception:
        pass

    try:
        import ctypes

        color = ctypes.c_ulong()
        opaque = ctypes.c_bool()
        if ctypes.windll.dwmapi.DwmGetColorizationColor(
            ctypes.byref(color), ctypes.byref(opaque)
        ) == 0:
            val = color.value
            r = (val >> 16) & 0xFF
            g = (val >> 8) & 0xFF
            b = val & 0xFF
            if r or g or b:
                return QColor(r, g, b)
    except Exception:
        pass

    return None


def get_cover_accent_color(image_path: str | None) -> tuple[int, int, int] | None:
    """Extracts an average mid-tone RGB tint from a game cover (cached)."""
    if not image_path or not os.path.isfile(image_path):
        return None
    if image_path in _ACCENT_COLOR_CACHE:
        return _ACCENT_COLOR_CACHE[image_path]
    if len(_ACCENT_COLOR_CACHE) > 256:
        _ACCENT_COLOR_CACHE.clear()
    try:
        with Image.open(image_path) as im:
            thumb = im.convert("RGB").resize((24, 24), Image.Resampling.BOX)
            raw = thumb.tobytes()
            pixels = [(raw[i], raw[i + 1], raw[i + 2]) for i in range(0, len(raw), 3)]
            valid = [p for p in pixels if 35 < (p[0] + p[1] + p[2]) / 3 < 220] or pixels
            if not valid:
                _ACCENT_COLOR_CACHE[image_path] = None
                return None
            res = (
                int(sum(p[0] for p in valid) / len(valid)),
                int(sum(p[1] for p in valid) / len(valid)),
                int(sum(p[2] for p in valid) / len(valid)),
            )
            _ACCENT_COLOR_CACHE[image_path] = res
            return res
    except Exception:
        _ACCENT_COLOR_CACHE[image_path] = None
        return None


def make_cropped_thumb(pix: QPixmap, tw: int, th: int) -> QPixmap:
    """Creates an aspect-ratio-preserving centered crop of a QPixmap."""
    if not pix or pix.isNull() or tw <= 0 or th <= 0:
        return pix
    scaled = pix.scaled(
        tw,
        th,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation,
    )
    x = max(0, (scaled.width() - tw) // 2)
    y = max(0, (scaled.height() - th) // 2)
    return scaled.copy(x, y, tw, th)


def window_stylesheet(dark: bool | None = None, use_transparent_win: bool = False) -> str:
    is_dark = isDarkTheme() if dark is None else dark
    bg = "transparent" if use_transparent_win else ("#202020" if is_dark else "#f3f3f3")

    card_bg = "rgba(32, 32, 38, 0.82)" if is_dark else "rgba(255, 255, 255, 0.90)"
    card_border = "rgba(255, 255, 255, 0.08)" if is_dark else "rgba(0, 0, 0, 0.08)"
    card_hover_bg = "rgba(42, 42, 50, 0.90)" if is_dark else "rgba(255, 255, 255, 0.98)"
    card_hover_border = "rgba(255, 255, 255, 0.16)" if is_dark else "rgba(0, 0, 0, 0.14)"

    return f"""
        MainWindow {{
            background-color: {bg};
        }}
        StackedWidget, QStackedWidget,
        #homeInterface, #settingsInterface,
        #homeScrollViewport, #settingsScrollViewport,
        #homeScrollWidget, #settingsScrollWidget,
        #gamesContainer {{
            background-color: transparent;
            background: transparent;
            border: none;
        }}
        SimpleCardWidget {{
            background-color: {card_bg};
            border: 1px solid {card_border};
            border-radius: 8px;
        }}
        SimpleCardWidget:hover {{
            background-color: {card_hover_bg};
            border: 1px solid {card_hover_border};
        }}
    """


def scroll_stylesheet(dark: bool | None = None) -> str:
    is_dark = isDarkTheme() if dark is None else dark
    handle = "rgba(255, 255, 255, 0.25)" if is_dark else "rgba(0, 0, 0, 0.22)"
    handle_hover = "rgba(255, 255, 255, 0.50)" if is_dark else "rgba(0, 0, 0, 0.42)"
    return f"""
        QScrollArea, #homeScrollViewport, #homeScrollWidget,
        #settingsScrollViewport, #settingsScrollWidget {{
            background: transparent;
            border: none;
        }}
        QScrollBar:vertical {{
            border: none;
            background: transparent;
            width: 5px;
            margin: 0px 2px 0px 0px;
        }}
        QScrollBar::handle:vertical {{
            background: {handle};
            min-height: 24px;
            border-radius: 2px;
        }}
        QScrollBar::handle:vertical:hover {{
            background: {handle_hover};
        }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
            border: none;
            background: none;
            height: 0px;
        }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
            background: none;
        }}
    """


def card_stylesheet(
    accent_rgb: tuple[int, int, int] | None = None,
    dark: bool | None = None,
) -> str:
    is_dark = isDarkTheme() if dark is None else dark
    if accent_rgb:
        r, g, b = accent_rgb
        if is_dark:
            bg_r = min(255, int(28 + r * 0.035))
            bg_g = min(255, int(28 + g * 0.035))
            bg_b = min(255, int(32 + b * 0.035))
            br_r = min(255, int(r * 0.7 + 50))
            br_g = min(255, int(g * 0.7 + 50))
            br_b = min(255, int(b * 0.7 + 50))
            return f"""
                SimpleCardWidget {{
                    background-color: rgba({bg_r}, {bg_g}, {bg_b}, 0.80);
                    border: 1px solid rgba({br_r}, {br_g}, {br_b}, 0.22);
                    border-radius: 8px;
                }}
                SimpleCardWidget:hover {{
                    background-color: rgba({min(255, bg_r + 8)}, {min(255, bg_g + 8)}, {min(255, bg_b + 10)}, 0.90);
                    border: 1px solid rgba({br_r}, {br_g}, {br_b}, 0.40);
                }}
            """
        bg_r = max(238, int(250 - (255 - r) * 0.04))
        bg_g = max(238, int(250 - (255 - g) * 0.04))
        bg_b = max(238, int(250 - (255 - b) * 0.04))
        return f"""
            SimpleCardWidget {{
                background-color: rgba({bg_r}, {bg_g}, {bg_b}, 0.92);
                border: 1px solid rgba({r}, {g}, {b}, 0.28);
                border-radius: 8px;
            }}
            SimpleCardWidget:hover {{
                background-color: rgba(255, 255, 255, 0.98);
                border: 1px solid rgba({r}, {g}, {b}, 0.48);
            }}
        """

    if is_dark:
        return """
            SimpleCardWidget {
                background-color: rgba(32, 32, 38, 0.80);
                border: 1px solid rgba(255, 255, 255, 0.08);
                border-radius: 8px;
            }
            SimpleCardWidget:hover {
                background-color: rgba(42, 42, 50, 0.90);
                border: 1px solid rgba(255, 255, 255, 0.16);
            }
        """
    return """
        SimpleCardWidget {
            background-color: rgba(255, 255, 255, 0.92);
            border: 1px solid rgba(0, 0, 0, 0.08);
            border-radius: 8px;
        }
        SimpleCardWidget:hover {
            background-color: rgba(255, 255, 255, 0.99);
            border: 1px solid rgba(0, 0, 0, 0.16);
        }
    """


def hero_card_stylesheet(state: str, dark: bool | None = None) -> str:
    is_dark = isDarkTheme() if dark is None else dark
    if state == "not_found":
        bg = "rgba(255, 152, 0, 0.14)" if is_dark else "rgba(255, 152, 0, 0.12)"
        border = "rgba(255, 152, 0, 0.45)"
    elif state == "running":
        bg = "rgba(239, 83, 80, 0.16)" if is_dark else "rgba(211, 47, 47, 0.10)"
        border = "rgba(239, 83, 80, 0.50)" if is_dark else "rgba(211, 47, 47, 0.40)"
    else:
        bg = "rgba(32, 32, 38, 0.80)" if is_dark else "rgba(255, 255, 255, 0.92)"
        border = "rgba(255, 255, 255, 0.08)" if is_dark else "rgba(0, 0, 0, 0.08)"
    return f"""
        SimpleCardWidget {{
            background-color: {bg};
            border: 1px solid {border};
            border-radius: 8px;
        }}
    """


def badge_stylesheet(kind: str, dark: bool | None = None) -> str:
    is_dark = isDarkTheme() if dark is None else dark
    if kind == "warning":
        color = "#ffb74d" if is_dark else "#b26a00"
        bg = "rgba(255, 152, 0, 0.20)" if is_dark else "rgba(255, 152, 0, 0.16)"
        border = "rgba(255, 152, 0, 0.40)"
    elif kind == "danger":
        color = "#ef9a9a" if is_dark else "#b71c1c"
        bg = "rgba(198, 40, 40, 0.28)" if is_dark else "rgba(211, 47, 47, 0.14)"
        border = "rgba(239, 83, 80, 0.45)"
    elif kind == "info":
        color = "#90caf9" if is_dark else "#1565c0"
        bg = "rgba(21, 101, 192, 0.22)" if is_dark else "rgba(25, 118, 210, 0.12)"
        border = "rgba(33, 150, 243, 0.38)"
    else:  # success / ready
        color = "#81c784" if is_dark else "#1b5e20"
        bg = "rgba(46, 125, 50, 0.25)" if is_dark else "rgba(46, 125, 50, 0.14)"
        border = "rgba(76, 175, 80, 0.40)"
    return (
        f"color: {color}; background: {bg}; border: 1px solid {border}; "
        "padding: 4px 12px; border-radius: 12px; font-weight: 600; font-size: 11px;"
    )


def log_stylesheet(dark: bool | None = None) -> str:
    is_dark = isDarkTheme() if dark is None else dark
    if is_dark:
        return """
            TextEdit {
                background: rgba(0, 0, 0, 0.35);
                border: 1px solid rgba(255, 255, 255, 0.08);
                border-radius: 6px;
                font-family: 'Cascadia Code', 'Consolas', 'JetBrains Mono', monospace;
                font-size: 11px;
                padding: 10px;
                color: rgba(255, 255, 255, 0.90);
            }
        """
    return """
        TextEdit {
            background: rgba(0, 0, 0, 0.04);
            border: 1px solid rgba(0, 0, 0, 0.10);
            border-radius: 6px;
            font-family: 'Cascadia Code', 'Consolas', 'JetBrains Mono', monospace;
            font-size: 11px;
            padding: 10px;
            color: rgba(0, 0, 0, 0.88);
        }
    """


def subtitle_stylesheet(dark: bool | None = None) -> str:
    is_dark = isDarkTheme() if dark is None else dark
    color = "rgba(255, 255, 255, 0.65)" if is_dark else "rgba(0, 0, 0, 0.62)"
    return f"font-size: 11px; color: {color};"


def close_steam_button_stylesheet(dark: bool | None = None) -> str:
    is_dark = isDarkTheme() if dark is None else dark
    text_color = "#ffffff" if is_dark else "#b71c1c"
    bg = "rgba(229, 57, 53, 0.24)" if is_dark else "rgba(229, 57, 53, 0.12)"
    bg_hover = "rgba(229, 57, 53, 0.40)" if is_dark else "rgba(229, 57, 53, 0.22)"
    bg_pressed = "rgba(229, 57, 53, 0.55)" if is_dark else "rgba(229, 57, 53, 0.32)"
    border = "rgba(239, 83, 80, 0.75)" if is_dark else "rgba(198, 40, 40, 0.55)"
    disabled_border = "rgba(255, 255, 255, 0.12)" if is_dark else "rgba(0, 0, 0, 0.12)"
    disabled_text = "rgba(255, 255, 255, 0.35)" if is_dark else "rgba(0, 0, 0, 0.35)"
    return f"""
        CloseSteamButton {{
            border: 1px solid {border};
            border-radius: 6px;
            background-color: {bg};
            color: {text_color};
        }}
        CloseSteamButton QLabel {{
            color: {text_color};
            font-weight: 600;
            font-size: 13px;
            background: transparent;
        }}
        CloseSteamButton:hover {{
            border: 1px solid rgba(239, 83, 80, 0.95);
            background-color: {bg_hover};
        }}
        CloseSteamButton:pressed {{
            background-color: {bg_pressed};
        }}
        CloseSteamButton:disabled {{
            border-color: {disabled_border};
            color: {disabled_text};
            background-color: transparent;
        }}
    """

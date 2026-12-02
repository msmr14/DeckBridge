"""Main Fluent Design window for DeckBridge."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from PyQt6.QtCore import QEasingCurve, QPropertyAnimation, QSize, Qt, QTimer
from PyQt6.QtGui import QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QListWidget,
    QSizePolicy,
    QSpacerItem,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    CheckBox,
    ComboBox,
    FlowLayout,
    FluentWindow,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    NavigationItemPosition,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    ScrollArea,
    SimpleCardWidget,
    StrongBodyLabel,
    SubtitleLabel,
    TextEdit,
    TitleLabel,
    ToolButton,
    TransparentPushButton,
    TransparentToolButton,
    qconfig,
    setThemeColor,
)
from qfluentwidgets import (
    FluentIcon as FIF,
)

from deckbridge.core.artwork import convert_and_save_image, copy_or_link_64bit
from deckbridge.core.config import (
    get_default_game_folders,
    load_app_config,
    save_app_config,
)
from deckbridge.core.i18n import LANGUAGES, I18NManager, tr
from deckbridge.core.models import DiscoveredGame, SyncOptions, SyncReport
from deckbridge.core.naming import parse_folder_list
from deckbridge.core.platform_utils import (
    get_resource_path,
    is_windows,
    normalize_path_key,
    open_directory,
    open_url,
    prune_covers_cache,
)
from deckbridge.core.steam_lifecycle import (
    get_active_steam_user,
    get_steam_path,
    get_steam_users_info,
    is_gamescope_session,
    is_steam_running,
)
from deckbridge.core.steam_lifecycle import (
    launch_steam as lifecycle_launch_steam,
)
from deckbridge.core.vdf_store import (
    calculate_steam_ids,
    is_safe_grid_path,
    is_safe_steam_user_id,
)
from deckbridge.gui.dialogs import CoverSelectorDialog, CryptoDonationDialog
from deckbridge.gui.theme import (
    apply_app_theme,
    badge_stylesheet,
    card_stylesheet,
    get_cover_accent_color,
    get_windows_accent_color,
    hero_card_stylesheet,
    log_stylesheet,
    make_cropped_thumb,
    scroll_stylesheet,
    subtitle_stylesheet,
    window_stylesheet,
)
from deckbridge.gui.widgets import (
    CloseSteamButton,
    DraggableSwitchButton,
    SteamStatusDot,
    TiltPosterLabel,
    configure_smooth_scroll,
    format_file_size,
)
from deckbridge.gui.workers import (
    CancellableWorker,
    CloseSteamWorker,
    ScanWorker,
    StatusPollWorker,
    SyncWorker,
)
from deckbridge.version import APP_NAME, APP_VERSION

logger = logging.getLogger("DeckBridge.GUI.MainWindow")


class MainWindow(FluentWindow):
    """Primary DeckBridge Fluent Design window."""

    def __init__(
        self,
        config_path: Path | str | None = None,
        auto_start_scan: bool = True,
    ) -> None:
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self._config_path = Path(config_path) if config_path is not None else None
        self._threads: set[CancellableWorker] = set()
        self._pixmap_cache: dict[str, QPixmap] = {}
        self._displayed_cards: set[str] = set()
        self._card_records: list[dict[str, object]] = []
        self._current_games: list[DiscoveredGame] = []
        self._folder_mtimes: dict[str, float] = {}
        self._last_steam_running: bool | None = None
        self._last_notified_steam_state: bool | None = None
        self._current_button_mode = "sync"
        self._hero_state = "ready"
        self._scanned_games_count = 0
        self._new_games_count = -1
        self._game_card_count = 0

        self.worker: SyncWorker | None = None
        self.scan_worker: ScanWorker | None = None
        self.close_worker: CloseSteamWorker | None = None
        self.poll_worker: StatusPollWorker | None = None

        # Load persisted settings
        self.config = load_app_config(self._config_path)
        self.game_folders = parse_folder_list(self.config.get("game_folders", []))
        if not self.game_folders:
            self.game_folders = get_default_game_folders(existing_only=True)

        # Initialize i18n and theme
        I18NManager.instance().set_language(self.config.get("language", "auto"))
        apply_app_theme(str(self.config.get("theme", "Auto")))

        # Prune stale temporary covers cache
        prune_covers_cache(max_files=150)

        # Set window icon
        icon_candidates = (
            ("DeckBridge.ico", "deckbridge.png", "DeckBridge_logo.png")
            if is_windows()
            else ("deckbridge.png", "DeckBridge_logo.png", "DeckBridge.ico")
        )
        for icon_name in icon_candidates:
            icon_path = get_resource_path(icon_name)
            if icon_path.is_file():
                self.setWindowIcon(QIcon(str(icon_path)))
                break

        self.resize(860, 620)
        self.setMinimumSize(760, 520)
        self.setMicaEffectEnabled(
            is_windows() and os.environ.get("QT_QPA_PLATFORM") != "offscreen"
        )
        self.updateFrameless()

        # Center on primary screen
        screen = QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            x = (geo.width() - self.width()) // 2 + geo.x()
            y = (geo.height() - self.height()) // 2 + geo.y()
            self.move(max(0, x), max(0, y))

        # Hide sidebar completely (single-header navigation)
        self.navigationInterface.hide()
        self.navigationInterface.setFixedWidth(0)
        self.navigationInterface.setReturnButtonVisible(False)
        if hasattr(self.navigationInterface, "panel") and hasattr(
            self.navigationInterface.panel, "bottomLayout"
        ):
            self.navigationInterface.panel.bottomLayout.setContentsMargins(0, 0, 0, 0)

        # TitleBar spacing and controls
        if hasattr(self.titleBar, "hBoxLayout"):
            self.titleBar.hBoxLayout.insertSpacing(0, 20)
            self.titleBar.hBoxLayout.insertSpacing(2, 6)

        btn_h = self.titleBar.minBtn.height() if hasattr(self.titleBar, "minBtn") else 32
        self.steam_dot = SteamStatusDot(self.titleBar)
        self.steam_dot.setFixedSize(btn_h, btn_h)
        self.steam_dot.clicked_callback = self.refresh_steam_status

        self.btn_header_settings = TransparentToolButton(FIF.SETTING, self.titleBar)
        self.btn_header_settings.setFixedSize(36, btn_h)
        self.btn_header_settings.setToolTip(tr("nav_settings"))
        self.btn_header_settings.clicked.connect(self.toggle_settings_view)

        if hasattr(self.titleBar, "buttonLayout"):
            self.titleBar.buttonLayout.insertWidget(0, self.steam_dot, 0, Qt.AlignmentFlag.AlignVCenter)
            self.titleBar.buttonLayout.insertSpacing(1, 4)
            self.titleBar.buttonLayout.insertWidget(
                2, self.btn_header_settings, 0, Qt.AlignmentFlag.AlignVCenter
            )
            self.titleBar.buttonLayout.insertSpacing(3, 8)
        else:
            tb_layout = self.titleBar.hBoxLayout
            tb_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)
            tb_layout.insertWidget(3, self.steam_dot, 0, Qt.AlignmentFlag.AlignVCenter)
            tb_layout.insertSpacing(4, 6)
            tb_layout.insertWidget(5, self.btn_header_settings, 0, Qt.AlignmentFlag.AlignVCenter)
            tb_layout.insertSpacing(6, 8)

        # Timers bound to MainWindow lifetime for safe copy-button feedback
        self._usdt_reset_timer = QTimer(self)
        self._usdt_reset_timer.setSingleShot(True)
        self._usdt_reset_timer.timeout.connect(self._reset_usdt_btn_text)

        self._trc_reset_timer = QTimer(self)
        self._trc_reset_timer.setSingleShot(True)
        self._trc_reset_timer.timeout.connect(self._reset_trc_btn_text)

        self.sync_windows_accent_color()

        # Build pages
        self.init_main_interface()
        self.init_settings_interface()
        self._apply_theme_styles()
        self.setup_system_blur_backdrop()

        # Subscribe to live theme changes
        qconfig.themeChanged.connect(self._apply_theme_styles)

        # Initial status & optional scan
        self.refresh_steam_status()
        if auto_start_scan:
            self.preview_scanned_games()

        # Non-blocking background monitor timer
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(2500)
        self.poll_timer.timeout.connect(self.poll_background_state)
        if auto_start_scan and self.config.get("auto_scan", True):
            self.poll_timer.start()

    # ------------------------------------------------------------------
    # Thread Management (Cooperative, Zero terminate())
    # ------------------------------------------------------------------
    def _track_thread(self, worker: CancellableWorker) -> None:
        self._threads.add(worker)
        worker.finished.connect(lambda w=worker: self._on_thread_finished(w))
        worker.finished.connect(worker.deleteLater)

    def _on_thread_finished(self, worker: CancellableWorker) -> None:
        self._threads.discard(worker)
        if self.worker is worker:
            self.worker = None
        if self.scan_worker is worker:
            self.scan_worker = None
        if self.close_worker is worker:
            self.close_worker = None
        if self.poll_worker is worker:
            self.poll_worker = None

    def cleanup(self) -> None:
        """Cooperatively stops timers and waits cleanly for background workers."""
        if hasattr(self, "poll_timer") and self.poll_timer.isActive():
            self.poll_timer.stop()
        try:
            qconfig.themeChanged.disconnect(self._apply_theme_styles)
        except Exception:
            pass

        for worker in list(self._threads):
            worker.cancel()
            if worker.isRunning():
                worker.wait(2000)

    def closeEvent(self, event) -> None:
        self.cleanup()
        super().closeEvent(event)
        if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            app: object = QApplication.instance()
            if isinstance(app, QApplication) and not app.quitOnLastWindowClosed():
                app.quit()

    def setSystemTitleBarButtonVisible(self, isVisible: bool) -> None:
        """Guards macOS NSWindow titlebar hooks during headless offscreen tests."""
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return
        if hasattr(super(), "setSystemTitleBarButtonVisible"):
            super().setSystemTitleBarButtonVisible(isVisible)

    def _updateSystemTitleBar(self) -> None:
        """Guards macOS NSWindow titlebar updates during headless offscreen tests."""
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return
        if hasattr(super(), "_updateSystemTitleBar"):
            super()._updateSystemTitleBar()

    # ------------------------------------------------------------------
    # Frameless Window & Backdrop Handling (Cross-Platform Safe)
    # ------------------------------------------------------------------
    def updateFrameless(self) -> None:
        """
        Configures frameless window cleanly per platform:
        - Headless offscreen QPA: sets FramelessWindowHint without calling native OS windowing APIs.
        - Windows: enforces FramelessWindowHint + DWM rounded corners without duplicate caption buttons.
        - Linux/macOS: delegates cleanly to qframelesswindow without Windows-only DWM calls.
        """
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            self.setWindowFlags(self.windowFlags() | Qt.WindowType.FramelessWindowHint)
            if sys.platform != "darwin":
                self.winId()
            return

        if sys.platform == "win32":
            stay_on_top = (
                Qt.WindowType.WindowStaysOnTopHint
                if (self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
                else Qt.WindowType(0)
            )
            self.setWindowFlags(
                self.windowFlags() | Qt.WindowType.FramelessWindowHint | stay_on_top
            )
            if hasattr(self, "windowEffect") and hasattr(self.windowEffect, "addWindowAnimation"):
                try:
                    self.windowEffect.addWindowAnimation(self.winId())
                except Exception:
                    pass
            try:
                if sys.getwindowsversion().build >= 22000:
                    import ctypes

                    ctypes.windll.dwmapi.DwmSetWindowAttribute(
                        int(self.winId()), 33, ctypes.byref(ctypes.c_int(2)), 4
                    )
            except Exception:
                pass
        else:
            super().updateFrameless()

    def setup_system_blur_backdrop(self) -> None:
        """Applies Windows 11 Acrylic/DWM blur on win32; keeps clean native rendering on Linux."""
        if sys.platform == "win32" and os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            try:
                import ctypes

                hwnd = int(self.winId())
                if hasattr(self, "windowEffect"):
                    self.windowEffect.enableBlurBehindWindow(hwnd)
                    self.windowEffect.addWindowAnimation(hwnd)
                    self.windowEffect.setAcrylicEffect(hwnd, gradientColor="161618A0")
                if sys.getwindowsversion().build >= 22621:
                    dwmapi = ctypes.windll.dwmapi
                    dwmapi.DwmSetWindowAttribute(hwnd, 38, ctypes.byref(ctypes.c_int(3)), 4)
                if sys.getwindowsversion().build >= 22000:
                    dwmapi = ctypes.windll.dwmapi
                    dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(ctypes.c_int(2)), 4)
            except Exception as exc:
                logger.debug("DWM backdrop notice: %s", exc)

        if hasattr(self, "stackedWidget") and self.stackedWidget:
            self.stackedWidget.setStyleSheet(
                "StackedWidget, QStackedWidget { background-color: transparent; border: none; }"
            )
            self.stackedWidget.setProperty("isTransparent", True)
        for iface in (
            getattr(self, "home_interface", None),
            getattr(self, "settings_interface", None),
        ):
            if iface is not None:
                iface.setProperty("isStackedTransparent", True)

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.setup_system_blur_backdrop()

    def paintEvent(self, e) -> None:
        if is_windows():
            painter = QPainter(self)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
            painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
        else:
            super().paintEvent(e)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self.titleBar.move(0, 0)
        self.titleBar.resize(self.width(), self.titleBar.height())

    def nativeEvent(self, eventType, message):
        if is_windows():
            try:
                from ctypes.wintypes import MSG

                msg = MSG.from_address(int(message))
                if msg.message in (0x001A, 0x0320) and self.config.get("sync_accent_color", True):
                    self.sync_windows_accent_color()
            except Exception:
                pass
        return super().nativeEvent(eventType, message)

    def sync_windows_accent_color(self) -> None:
        if not self.config.get("sync_accent_color", True):
            return
        accent = get_windows_accent_color()
        if accent and accent.isValid():
            setThemeColor(accent)

    def _apply_theme_styles(self, *_args) -> None:
        """Refreshes all stylesheets cleanly for both Light and Dark themes."""
        self.setStyleSheet(window_stylesheet(use_transparent_win=is_windows()))
        if hasattr(self, "home_scroll"):
            self.home_scroll.setStyleSheet(scroll_stylesheet())
        if hasattr(self, "settings_scroll"):
            self.settings_scroll.setStyleSheet(scroll_stylesheet())
        if hasattr(self, "btn_close_steam"):
            self.btn_close_steam.apply_theme()
        if hasattr(self, "log_text"):
            self.log_text.setStyleSheet(log_stylesheet())
        if hasattr(self, "hero_card"):
            self.hero_card.setStyleSheet(hero_card_stylesheet(self._hero_state))
        self._refresh_card_styles()

    def _refresh_card_styles(self) -> None:
        for rec in self._card_records:
            card = rec.get("card")
            cover_path = rec.get("cover_path")
            path_lbl = rec.get("path_label")
            status_tag = rec.get("status_tag")
            is_reg = bool(rec.get("is_registered", False))
            if isinstance(card, SimpleCardWidget):
                rgb = get_cover_accent_color(str(cover_path)) if cover_path else None
                card.setStyleSheet(card_stylesheet(accent_rgb=rgb))
            if isinstance(path_lbl, CaptionLabel):
                path_lbl.setStyleSheet(subtitle_stylesheet())
            if isinstance(status_tag, CaptionLabel):
                status_tag.setStyleSheet(badge_stylesheet("success" if is_reg else "info"))

    # ------------------------------------------------------------------
    # Notifications & Non-Blocking Background Polling
    # ------------------------------------------------------------------
    def show_toast(self, kind: str, title: str, content: str, duration: int = 3500) -> InfoBar:
        factories = {
            "info": InfoBar.info,
            "success": InfoBar.success,
            "warning": InfoBar.warning,
            "error": InfoBar.error,
        }
        factory = factories.get(kind.lower(), InfoBar.info)
        return factory(
            title=title,
            content=content,
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            position=InfoBarPosition.BOTTOM_RIGHT,
            duration=duration,
            parent=self,
        )

    def notify_steam_state_change(self, is_running: bool) -> None:
        if self._last_notified_steam_state == is_running:
            return
        self._last_notified_steam_state = is_running
        if is_running:
            self.show_toast(
                "warning",
                title=tr("info_steam_running_title"),
                content=tr("info_steam_running_msg"),
                duration=4000,
            )
        else:
            self.show_toast(
                "success",
                title=tr("info_steam_closed_title"),
                content=tr("info_steam_closed_msg"),
                duration=4000,
            )

    def poll_background_state(self) -> None:
        """Triggers non-blocking Steam & folder polling off the UI thread."""
        if not self.config.get("auto_scan", True):
            return
        if (self.worker and self.worker.isRunning()) or (
            self.poll_worker and self.poll_worker.isRunning()
        ):
            return

        worker = StatusPollWorker(self.game_folders)
        self.poll_worker = worker
        self._track_thread(worker)
        worker.status_ready.connect(self._on_poll_status_ready)
        worker.start()

    def _on_poll_status_ready(self, is_running: bool, mtimes: dict[str, float]) -> None:
        if self._last_steam_running is not None and is_running != self._last_steam_running:
            self.refresh_steam_status(steam_running_override=is_running)
            self.notify_steam_state_change(is_running)
        self._last_steam_running = is_running

        changed = False
        for folder, mtime in mtimes.items():
            if folder not in self._folder_mtimes:
                self._folder_mtimes[folder] = mtime
            elif self._folder_mtimes[folder] != mtime:
                self._folder_mtimes[folder] = mtime
                changed = True

        if changed and not (self.scan_worker and self.scan_worker.isRunning()):
            self.preview_scanned_games()

    def toggle_settings_view(self) -> None:
        if self.stackedWidget.currentWidget() == self.settings_interface:
            self.switchTo(self.home_interface)
        else:
            self.switchTo(self.settings_interface)

    # ------------------------------------------------------------------
    # Main Library Interface
    # ------------------------------------------------------------------
    def init_main_interface(self) -> None:
        self.home_interface = QWidget(self)
        self.home_interface.setObjectName("homeInterface")
        root_layout = QVBoxLayout(self.home_interface)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        self.home_scroll = ScrollArea(self.home_interface)
        self.home_scroll.setWidgetResizable(True)
        self.home_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        configure_smooth_scroll(self.home_scroll)
        self.home_scroll.enableTransparentBackground()
        if self.home_scroll.viewport():
            self.home_scroll.viewport().setObjectName("homeScrollViewport")
            self.home_scroll.viewport().setAutoFillBackground(False)

        home_scroll_widget = QWidget()
        home_scroll_widget.setObjectName("homeScrollWidget")
        home_scroll_layout = QVBoxLayout(home_scroll_widget)
        home_scroll_layout.setContentsMargins(20, 16, 20, 16)
        home_scroll_layout.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)

        home_container = QWidget(home_scroll_widget)
        home_container.setMaximumWidth(860)
        home_container.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(home_container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        # 1. Hero Status & Action Card
        self.hero_card = SimpleCardWidget(home_container)
        self.status_card = self.hero_card
        self.hero_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.hero_card.setMinimumWidth(0)
        hero_main_layout = QVBoxLayout(self.hero_card)
        hero_main_layout.setContentsMargins(20, 16, 20, 16)
        hero_main_layout.setSpacing(10)

        hero_top_row = QHBoxLayout()
        hero_top_row.setSpacing(10)
        hero_top_row.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        self.status_icon = ToolButton(FIF.ACCEPT, self.hero_card)
        self.status_icon.setEnabled(False)
        self.status_icon.setFixedSize(36, 36)
        self.status_icon.setIconSize(QSize(18, 18))
        hero_top_row.addWidget(self.status_icon)

        status_info_col = QVBoxLayout()
        status_info_col.setSpacing(3)
        status_info_col.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        badge_row = QHBoxLayout()
        badge_row.setSpacing(0)
        self.steam_title = StrongBodyLabel(tr("steam_title_default"), self.hero_card)
        self.steam_title.hide()
        self.status_badge = CaptionLabel(tr("badge_checking"), self.hero_card)
        badge_row.addWidget(self.status_badge)
        badge_row.addStretch(1)

        self.steam_desc = CaptionLabel(tr("desc_checking"), self.hero_card)
        self.steam_desc.setWordWrap(True)
        self.steam_desc.setStyleSheet("font-size: 12px;")

        status_info_col.addLayout(badge_row)
        status_info_col.addWidget(self.steam_desc)
        hero_top_row.addLayout(status_info_col, 1)

        actions_row = QHBoxLayout()
        actions_row.setSpacing(10)
        actions_row.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        self.action_stack = QStackedWidget(self.hero_card)
        self.action_stack.setFixedSize(235, 40)
        self.action_stack_opacity = QGraphicsOpacityEffect(self.action_stack)
        self.action_stack.setGraphicsEffect(self.action_stack_opacity)

        self.btn_sync = PrimaryPushButton(tr("btn_sync"), self.action_stack, FIF.SYNC)
        self.btn_sync.setFixedSize(235, 40)
        self.btn_sync.setToolTip(tr("btn_sync_tip"))
        self.btn_sync.clicked.connect(self.start_sync)
        self.action_stack.addWidget(self.btn_sync)

        self.btn_close_steam = CloseSteamButton(tr("btn_close_steam"), self.action_stack)
        self.btn_close_steam.setToolTip(tr("btn_close_steam_tip"))
        self.btn_close_steam.clicked.connect(self.close_steam)
        self.action_stack.addWidget(self.btn_close_steam)

        self.btn_browse_hero = PushButton(tr("btn_browse_steam"), self.action_stack, FIF.FOLDER)
        self.btn_browse_hero.setFixedSize(235, 40)
        self.btn_browse_hero.setToolTip(tr("desc_not_found"))
        self.btn_browse_hero.clicked.connect(self.browse_steam_dir)
        self.action_stack.addWidget(self.btn_browse_hero)

        self.btn_launch_steam = PrimaryPushButton(
            tr("btn_launch_steam"), self.action_stack, FIF.PLAY
        )
        self.btn_launch_steam.setFixedSize(235, 40)
        self.btn_launch_steam.setToolTip(tr("btn_launch_steam"))
        self.btn_launch_steam.clicked.connect(self.launch_steam)
        self.action_stack.addWidget(self.btn_launch_steam)

        actions_row.addWidget(self.action_stack)

        self.btn_download_steam = PushButton(tr("btn_download_steam"), self.hero_card, FIF.GLOBE)
        self.btn_download_steam.setFixedSize(140, 40)
        self.btn_download_steam.setVisible(False)
        self.btn_download_steam.setToolTip(tr("btn_download_steam"))
        self.btn_download_steam.clicked.connect(self.open_steam_website)
        actions_row.addWidget(self.btn_download_steam)

        hero_top_row.addLayout(actions_row)
        hero_main_layout.addLayout(hero_top_row)

        self.progress_bar = ProgressBar(self.hero_card)
        self.progress_bar.setValue(0)
        self.progress_bar.setFixedHeight(3)
        self.progress_bar.setVisible(False)
        hero_main_layout.addWidget(self.progress_bar)

        layout.addWidget(self.hero_card)

        # 2. Games Header & Bulk Selection
        games_header = QHBoxLayout()
        games_header.setContentsMargins(4, 8, 4, 0)
        games_header.setSpacing(8)
        self.lbl_games_title = SubtitleLabel(tr("games_title_scanning"), home_container)
        self.lbl_games_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        games_header.addWidget(self.lbl_games_title, 1)

        self.btn_select_all = TransparentPushButton(
            tr("btn_select_all"), home_container, FIF.CHECKBOX
        )
        self.btn_select_all.clicked.connect(self.select_all_games)
        games_header.addWidget(self.btn_select_all)

        self.btn_deselect_all = TransparentPushButton(
            tr("btn_deselect_all"), home_container, FIF.CLEAR_SELECTION
        )
        self.btn_deselect_all.clicked.connect(self.deselect_all_games)
        games_header.addWidget(self.btn_deselect_all)

        layout.addLayout(games_header)

        self.games_container = QWidget(home_container)
        self.games_container.setObjectName("gamesContainer")
        self.games_layout = QGridLayout(self.games_container)
        self.games_layout.setContentsMargins(0, 0, 0, 0)
        self.games_layout.setSpacing(12)

        self._games_spacer = QSpacerItem(
            0, 0, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding
        )
        self.games_layout.addItem(self._games_spacer, 100000, 0, 1, 1)

        layout.addWidget(self.games_container)
        layout.addStretch(1)

        home_scroll_layout.addWidget(home_container)
        self.home_scroll.setWidget(home_scroll_widget)
        root_layout.addWidget(self.home_scroll)

        self.nav_home = self.addSubInterface(
            self.home_interface,
            FIF.HOME,
            tr("nav_home"),
            NavigationItemPosition.TOP,
        )

    # ------------------------------------------------------------------
    # Settings Interface
    # ------------------------------------------------------------------
    def init_settings_interface(self) -> None:
        self.settings_interface = QWidget(self)
        self.settings_interface.setObjectName("settingsInterface")
        root_layout = QVBoxLayout(self.settings_interface)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        self.settings_scroll = ScrollArea(self.settings_interface)
        self.settings_scroll.setWidgetResizable(True)
        self.settings_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        configure_smooth_scroll(self.settings_scroll)
        self.settings_scroll.enableTransparentBackground()
        if self.settings_scroll.viewport():
            self.settings_scroll.viewport().setObjectName("settingsScrollViewport")
            self.settings_scroll.viewport().setAutoFillBackground(False)

        settings_scroll_widget = QWidget()
        settings_scroll_widget.setObjectName("settingsScrollWidget")
        settings_scroll_layout = QVBoxLayout(settings_scroll_widget)
        settings_scroll_layout.setContentsMargins(20, 16, 20, 16)
        settings_scroll_layout.setAlignment(
            Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter
        )

        settings_container = QWidget(settings_scroll_widget)
        settings_container.setMaximumWidth(860)
        settings_container.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(settings_container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        header_row = QHBoxLayout()
        header_row.setSpacing(12)
        self.btn_back_home = PushButton(
            tr("btn_back_to_library"), settings_container, FIF.LEFT_ARROW
        )
        self.btn_back_home.setFixedWidth(180)
        self.btn_back_home.clicked.connect(lambda: self.switchTo(self.home_interface))
        self.lbl_settings_title = TitleLabel(tr("settings_title"), settings_container)
        header_row.addWidget(self.btn_back_home)
        header_row.addWidget(self.lbl_settings_title)
        header_row.addStretch(1)
        layout.addLayout(header_row)

        # Card 0: Language & Theme
        self.lang_card = SimpleCardWidget(settings_container)
        lt_vbox = QVBoxLayout(self.lang_card)
        lt_vbox.setContentsMargins(18, 14, 18, 14)
        lt_vbox.setSpacing(12)

        lang_row = QHBoxLayout()
        lang_row.setSpacing(14)
        l_info = QVBoxLayout()
        l_info.setSpacing(2)
        self.lbl_lang_subtitle = SubtitleLabel(tr("sec_language"), self.lang_card)
        self.lbl_lang_subtitle.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.lbl_lang_desc = CaptionLabel(tr("sec_language_desc"), self.lang_card)
        self.lbl_lang_desc.setWordWrap(True)
        self.lbl_lang_desc.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        l_info.addWidget(self.lbl_lang_subtitle)
        l_info.addWidget(self.lbl_lang_desc)

        self.cmb_language = ComboBox(self.lang_card)
        self.cmb_language.setFixedWidth(200)
        for code, label in LANGUAGES.items():
            self.cmb_language.addItem(label, userData=code)
        idx = self.cmb_language.findData(self.config.get("language", "auto"))
        if idx >= 0:
            self.cmb_language.setCurrentIndex(idx)
        self.cmb_language.currentIndexChanged.connect(self.on_language_changed)

        lang_row.addLayout(l_info, 1)
        lang_row.addWidget(self.cmb_language)
        lt_vbox.addLayout(lang_row)

        theme_row = QHBoxLayout()
        theme_row.setSpacing(14)
        t_info = QVBoxLayout()
        t_info.setSpacing(2)
        self.lbl_theme_title = StrongBodyLabel(tr("sec_theme"), self.lang_card)
        self.lbl_theme_title.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.lbl_theme_desc = CaptionLabel(tr("sec_theme_desc"), self.lang_card)
        self.lbl_theme_desc.setWordWrap(True)
        self.lbl_theme_desc.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        t_info.addWidget(self.lbl_theme_title)
        t_info.addWidget(self.lbl_theme_desc)

        self.cmb_theme = ComboBox(self.lang_card)
        self.cmb_theme.setFixedWidth(200)
        self._populate_theme_combo()
        self.cmb_theme.currentIndexChanged.connect(self.on_theme_changed)

        theme_row.addLayout(t_info, 1)
        theme_row.addWidget(self.cmb_theme)
        lt_vbox.addLayout(theme_row)

        layout.addWidget(self.lang_card)

        # Card 1: Game Folders
        folders_card = SimpleCardWidget(settings_container)
        f_layout = QVBoxLayout(folders_card)
        f_layout.setContentsMargins(18, 14, 18, 14)
        f_layout.setSpacing(12)

        self.lbl_folders_subtitle = SubtitleLabel(tr("sec_folders"), folders_card)
        self.lbl_folders_subtitle.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.lbl_folders_desc = CaptionLabel(tr("sec_folders_desc"), folders_card)
        self.lbl_folders_desc.setWordWrap(True)
        self.lbl_folders_desc.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        f_layout.addWidget(self.lbl_folders_subtitle)
        f_layout.addWidget(self.lbl_folders_desc)

        self.list_folders = QListWidget(folders_card)
        self.list_folders.setFixedHeight(120)
        for folder in self.game_folders:
            self.list_folders.addItem(folder)
        f_layout.addWidget(self.list_folders)

        f_btn_row = FlowLayout(needAni=False)
        f_btn_row.setContentsMargins(0, 0, 0, 0)
        f_btn_row.setHorizontalSpacing(8)
        f_btn_row.setVerticalSpacing(8)
        self.btn_add_folder = PushButton(tr("btn_add_folder"), folders_card, FIF.FOLDER)
        self.btn_add_folder.setToolTip(tr("btn_add_folder_tip"))
        self.btn_add_folder.clicked.connect(self.add_folder)
        self.btn_remove_folder = PushButton(tr("btn_remove_folder"), folders_card, FIF.DELETE)
        self.btn_remove_folder.setToolTip(tr("btn_remove_folder_tip"))
        self.btn_remove_folder.clicked.connect(self.remove_folder)
        self.btn_detect_launchers = PushButton(
            tr("btn_detect_launchers"), folders_card, FIF.SEARCH
        )
        self.btn_detect_launchers.setToolTip(tr("btn_detect_launchers_tip"))
        self.btn_detect_launchers.clicked.connect(self.detect_launchers)
        self.btn_reset_folders = PushButton(tr("btn_reset_folders"), folders_card, FIF.SYNC)
        self.btn_reset_folders.setToolTip(tr("btn_reset_folders_tip"))
        self.btn_reset_folders.clicked.connect(self.reset_folders)
        for btn in (
            self.btn_add_folder,
            self.btn_remove_folder,
            self.btn_detect_launchers,
            self.btn_reset_folders,
        ):
            f_btn_row.addWidget(btn)
        f_layout.addLayout(f_btn_row)
        layout.addWidget(folders_card)

        # Card 2: Steam Configuration
        steam_card = SimpleCardWidget(settings_container)
        s_layout = QVBoxLayout(steam_card)
        s_layout.setContentsMargins(18, 14, 18, 14)
        s_layout.setSpacing(12)

        self.lbl_steam_subtitle = SubtitleLabel(tr("sec_steam"), steam_card)
        self.lbl_steam_subtitle.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        s_layout.addWidget(self.lbl_steam_subtitle)

        path_row = QHBoxLayout()
        path_row.setSpacing(16)
        path_info = QVBoxLayout()
        path_info.setSpacing(2)
        self.lbl_path_title = StrongBodyLabel(tr("lbl_steam_path"), steam_card)
        self.lbl_path_title.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.lbl_path_desc = CaptionLabel(tr("lbl_steam_path_desc"), steam_card)
        self.lbl_path_desc.setWordWrap(True)
        self.lbl_path_desc.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        path_info.addWidget(self.lbl_path_title)
        path_info.addWidget(self.lbl_path_desc)

        path_ctrl = QHBoxLayout()
        path_ctrl.setSpacing(8)
        self.txt_steam_path = LineEdit(steam_card)
        self.txt_steam_path.setMinimumWidth(140)
        self.txt_steam_path.setMaximumWidth(320)
        default_steam = self.config.get("steam_path") or get_steam_path() or ""
        self.txt_steam_path.setText(default_steam)
        self.txt_steam_path.setPlaceholderText(tr("placeholder_steam_path"))
        self.txt_steam_path.textChanged.connect(self.on_steam_path_changed)
        self.btn_browse_steam = PushButton(tr("btn_browse"), steam_card, FIF.FOLDER)
        self.btn_browse_steam.setFixedWidth(110)
        self.btn_browse_steam.clicked.connect(self.browse_steam_dir)
        path_ctrl.addWidget(self.txt_steam_path)
        path_ctrl.addWidget(self.btn_browse_steam)
        path_row.addLayout(path_info, 1)
        path_row.addLayout(path_ctrl)
        s_layout.addLayout(path_row)

        user_row = QHBoxLayout()
        user_row.setSpacing(16)
        user_info = QVBoxLayout()
        user_info.setSpacing(2)
        self.lbl_account_title = StrongBodyLabel(tr("lbl_steam_account"), steam_card)
        self.lbl_account_title.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.lbl_account_desc = CaptionLabel(tr("lbl_steam_account_desc"), steam_card)
        self.lbl_account_desc.setWordWrap(True)
        self.lbl_account_desc.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        user_info.addWidget(self.lbl_account_title)
        user_info.addWidget(self.lbl_account_desc)

        self.cmb_steam_users = ComboBox(steam_card)
        self.cmb_steam_users.setFixedWidth(280)
        self.populate_steam_users(default_steam)
        self.cmb_steam_users.currentIndexChanged.connect(self.on_user_changed)
        user_row.addLayout(user_info, 1)
        user_row.addWidget(self.cmb_steam_users)
        s_layout.addLayout(user_row)
        layout.addWidget(steam_card)

        # Card 3: Sync & Safety Options
        options_card = SimpleCardWidget(settings_container)
        o_layout = QVBoxLayout(options_card)
        o_layout.setContentsMargins(18, 16, 18, 16)
        o_layout.setSpacing(14)

        self.lbl_options_subtitle = SubtitleLabel(tr("sec_options"), options_card)
        self.lbl_options_subtitle.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        o_layout.addWidget(self.lbl_options_subtitle)

        self.lbl_art_title, self.lbl_art_desc, self.sw_download_art = self._add_switch_row(
            o_layout,
            options_card,
            tr("lbl_art"),
            tr("lbl_art_desc"),
            bool(self.config.get("download_artwork", True)),
            self.persist_settings,
        )
        self.lbl_bak_title, self.lbl_bak_desc, self.sw_backup = self._add_switch_row(
            o_layout,
            options_card,
            tr("lbl_backup"),
            tr("lbl_backup_desc"),
            bool(self.config.get("backup_shortcuts", True)),
            self.persist_settings,
        )
        self.lbl_auto_scan_title, self.lbl_auto_scan_desc, self.sw_auto_scan = self._add_switch_row(
            o_layout,
            options_card,
            tr("lbl_auto_scan"),
            tr("lbl_auto_scan_desc"),
            bool(self.config.get("auto_scan", True)),
            self.on_auto_scan_toggled,
        )

        sgdb_row = QHBoxLayout()
        sgdb_info = QVBoxLayout()
        sgdb_info.setSpacing(4)
        self.lbl_sgdb_title = StrongBodyLabel(tr("lbl_steamgriddb_key"), options_card)
        self.lbl_sgdb_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_sgdb_desc = CaptionLabel(tr("lbl_steamgriddb_key_desc"), options_card)
        self.lbl_sgdb_desc.setWordWrap(True)
        self.lbl_sgdb_desc.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        sgdb_info.addWidget(self.lbl_sgdb_title)
        sgdb_info.addWidget(self.lbl_sgdb_desc)
        self.txt_steamgriddb_key = LineEdit(options_card)
        self.txt_steamgriddb_key.setPlaceholderText(tr("placeholder_steamgriddb_key"))
        self.txt_steamgriddb_key.setText(self.config.get("steamgriddb_key", ""))
        self.txt_steamgriddb_key.textChanged.connect(self.persist_settings)
        self.txt_steamgriddb_key.setFixedWidth(280)
        sgdb_row.addLayout(sgdb_info, 1)
        sgdb_row.addSpacing(16)
        sgdb_row.addWidget(self.txt_steamgriddb_key)
        o_layout.addLayout(sgdb_row)

        (
            self.lbl_life_title,
            self.lbl_life_desc,
            self.sw_auto_steam_lifecycle,
        ) = self._add_switch_row(
            o_layout,
            options_card,
            tr("lbl_auto_steam_lifecycle"),
            tr("lbl_auto_steam_lifecycle_desc"),
            bool(self.config.get("auto_steam_lifecycle", False)),
            self.persist_settings,
        )
        layout.addWidget(options_card)

        # Card 4: Operation Log
        self.log_card = SimpleCardWidget(settings_container)
        log_layout = QVBoxLayout(self.log_card)
        log_layout.setContentsMargins(18, 16, 18, 16)
        log_layout.setSpacing(12)

        log_header = QHBoxLayout()
        log_title_col = QVBoxLayout()
        log_title_col.setSpacing(2)
        self.lbl_log_title = SubtitleLabel(tr("sec_log"), self.log_card)
        self.lbl_log_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_log_desc = CaptionLabel(tr("sec_log_desc"), self.log_card)
        self.lbl_log_desc.setWordWrap(True)
        self.lbl_log_desc.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        log_title_col.addWidget(self.lbl_log_title)
        log_title_col.addWidget(self.lbl_log_desc)
        log_header.addLayout(log_title_col, 1)

        self.btn_copy_log = PushButton(tr("btn_copy_log"), self.log_card, FIF.COPY)
        self.btn_copy_log.clicked.connect(self.copy_log_to_clipboard)
        self.btn_clear_log = PushButton(tr("btn_clear_log"), self.log_card, FIF.DELETE)
        self.btn_clear_log.clicked.connect(self._clear_log)
        log_header.addWidget(self.btn_copy_log)
        log_header.addWidget(self.btn_clear_log)
        log_layout.addLayout(log_header)

        self.log_text = TextEdit(self.log_card)
        self.log_text.setReadOnly(True)
        self.log_text.setFixedHeight(220)
        self.log_text.document().setMaximumBlockCount(2000)
        log_layout.addWidget(self.log_text)
        layout.addWidget(self.log_card)

        # Card 5: Donations
        self.donate_card = SimpleCardWidget(settings_container)
        donate_layout = QVBoxLayout(self.donate_card)
        donate_layout.setContentsMargins(18, 16, 18, 16)
        donate_layout.setSpacing(12)

        self.lbl_donate_title = SubtitleLabel(tr("sec_donate"), self.donate_card)
        self.lbl_donate_title.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.lbl_donate_desc = CaptionLabel(tr("sec_donate_desc"), self.donate_card)
        self.lbl_donate_desc.setWordWrap(True)
        self.lbl_donate_desc.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        donate_layout.addWidget(self.lbl_donate_title)
        donate_layout.addWidget(self.lbl_donate_desc)

        buttons_flow = FlowLayout(needAni=False)
        buttons_flow.setSpacing(10)
        buttons_flow.setContentsMargins(0, 4, 0, 0)

        self.btn_tribute = PrimaryPushButton(
            tr("btn_donate_tribute"), self.donate_card, FIF.HEART
        )
        self.btn_tribute.clicked.connect(lambda: open_url("https://web.tribute.tg/d/SsO"))

        self.btn_boosty = PushButton(tr("btn_donate_boosty"), self.donate_card, FIF.CAFE)
        self.btn_boosty.clicked.connect(lambda: open_url("https://boosty.to/n300l/donate"))

        self.btn_show_crypto = PushButton(tr("btn_show_crypto_qr"), self.donate_card, FIF.QRCODE)
        self.btn_show_crypto.clicked.connect(lambda: CryptoDonationDialog(self).exec())

        self.btn_copy_usdt = PushButton("USDT (BEP20)", self.donate_card, FIF.COPY)
        self.btn_copy_usdt.clicked.connect(self._copy_usdt_bep20)

        self.btn_copy_trc = PushButton("USDT (TRC20)", self.donate_card, FIF.COPY)
        self.btn_copy_trc.clicked.connect(self._copy_usdt_trc20)

        for btn in (
            self.btn_tribute,
            self.btn_boosty,
            self.btn_show_crypto,
            self.btn_copy_usdt,
            self.btn_copy_trc,
        ):
            buttons_flow.addWidget(btn)
        donate_layout.addLayout(buttons_flow)
        layout.addWidget(self.donate_card)

        # Card 6: About
        self.about_card = SimpleCardWidget(settings_container)
        about_layout = QHBoxLayout(self.about_card)
        about_layout.setContentsMargins(18, 16, 18, 16)
        about_layout.setSpacing(12)

        about_col = QVBoxLayout()
        about_col.setSpacing(2)
        self.lbl_about_title = SubtitleLabel(f"{APP_NAME} v{APP_VERSION}", self.about_card)
        self.lbl_about_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_about_desc = CaptionLabel(tr("about_desc"), self.about_card)
        self.lbl_about_desc.setWordWrap(True)
        self.lbl_about_desc.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        about_col.addWidget(self.lbl_about_title)
        about_col.addWidget(self.lbl_about_desc)
        about_layout.addLayout(about_col, 1)

        self.btn_github = PushButton("GitHub", self.about_card, FIF.GITHUB)
        self.btn_github.clicked.connect(
            lambda: open_url("https://github.com/msmr14/DeckBridge")
        )
        about_layout.addWidget(self.btn_github)
        layout.addWidget(self.about_card)
        layout.addStretch(1)

        settings_scroll_layout.addWidget(settings_container)
        self.settings_scroll.setWidget(settings_scroll_widget)
        root_layout.addWidget(self.settings_scroll)

        self.nav_settings = self.addSubInterface(
            self.settings_interface,
            FIF.SETTING,
            tr("nav_settings"),
            NavigationItemPosition.BOTTOM,
        )

    def _add_switch_row(
        self,
        parent_layout: QVBoxLayout,
        parent_widget: QWidget,
        title_text: str,
        desc_text: str,
        checked: bool,
        callback,
    ) -> tuple[StrongBodyLabel, CaptionLabel, DraggableSwitchButton]:
        row = QHBoxLayout()
        info = QVBoxLayout()
        info.setSpacing(4)
        lbl_title = StrongBodyLabel(title_text, parent_widget)
        lbl_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lbl_desc = CaptionLabel(desc_text, parent_widget)
        lbl_desc.setWordWrap(True)
        lbl_desc.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        info.addWidget(lbl_title)
        info.addWidget(lbl_desc)
        sw = DraggableSwitchButton(parent_widget)
        sw.setChecked(checked)
        sw.checkedChanged.connect(callback)
        row.addLayout(info, 1)
        row.addSpacing(16)
        row.addWidget(sw)
        parent_layout.addLayout(row)
        return lbl_title, lbl_desc, sw

    def _populate_theme_combo(self) -> None:
        self.cmb_theme.blockSignals(True)
        try:
            current_val = self.config.get("theme", "Auto")
            self.cmb_theme.clear()
            self.cmb_theme.addItem(tr("theme_auto"), userData="Auto")
            self.cmb_theme.addItem(tr("theme_dark"), userData="Dark")
            self.cmb_theme.addItem(tr("theme_light"), userData="Light")
            idx = self.cmb_theme.findData(current_val)
            self.cmb_theme.setCurrentIndex(idx if idx >= 0 else 0)
        finally:
            self.cmb_theme.blockSignals(False)

    def _reset_usdt_btn_text(self) -> None:
        if hasattr(self, "btn_copy_usdt"):
            self.btn_copy_usdt.setText("USDT (BEP20)")

    def _reset_trc_btn_text(self) -> None:
        if hasattr(self, "btn_copy_trc"):
            self.btn_copy_trc.setText("USDT (TRC20)")

    def _clear_log(self) -> None:
        if hasattr(self, "log_text"):
            self.log_text.clear()

    def _copy_usdt_bep20(self) -> None:
        cb = QApplication.clipboard()
        if cb:
            cb.setText("0xb9e67030ab0f38d1d88e4eaa605fb2acf0aa0ba3")
        self.show_toast(
            "success",
            title=tr("sec_donate"),
            content=tr("toast_address_copied", coin="USDT (BEP20)"),
            duration=3500,
        )
        self.btn_copy_usdt.setText(tr("badge_copied"))
        self._usdt_reset_timer.start(2500)

    def _copy_usdt_trc20(self) -> None:
        cb = QApplication.clipboard()
        if cb:
            cb.setText("TQ4RwzWxs4kD6WXFgJkejRMSeAPsGUTv44")
        self.show_toast(
            "success",
            title=tr("sec_donate"),
            content=tr("toast_address_copied", coin="USDT (TRC20)"),
            duration=3500,
        )
        self.btn_copy_trc.setText(tr("badge_copied"))
        self._trc_reset_timer.start(2500)

    # ------------------------------------------------------------------
    # Settings & Language Callbacks
    # ------------------------------------------------------------------
    def append_log(self, text: str) -> None:
        self.log_text.append(text)

    def copy_log_to_clipboard(self) -> None:
        text = self.log_text.toPlainText()
        if text:
            cb = QApplication.clipboard()
            if cb:
                cb.setText(text)
            self.show_toast(
                "info",
                title=tr("sec_log"),
                content=tr("log_copied_msg"),
                duration=2500,
            )

    def on_language_changed(self, _idx: int) -> None:
        code = str(self.cmb_language.currentData() or "auto")
        self.config["language"] = code
        I18NManager.instance().set_language(code)
        save_app_config(self.config, self._config_path)
        self.retranslate_ui()

    def on_theme_changed(self, _idx: int) -> None:
        theme_val = str(self.cmb_theme.currentData() or "Auto")
        self.config["theme"] = theme_val
        apply_app_theme(theme_val)
        save_app_config(self.config, self._config_path)
        self._apply_theme_styles()

    def retranslate_ui(self) -> None:
        self.nav_home.setText(tr("nav_home"))
        self.nav_settings.setText(tr("nav_settings"))
        self.btn_header_settings.setToolTip(tr("nav_settings"))
        self.btn_back_home.setText(tr("btn_back_to_library"))

        self.btn_close_steam.setText(tr("btn_close_steam"))
        self.btn_close_steam.setToolTip(tr("btn_close_steam_tip"))
        self.btn_browse_hero.setText(tr("btn_browse_steam"))
        self.btn_launch_steam.setText(tr("btn_launch_steam"))
        self.btn_download_steam.setText(tr("btn_download_steam"))
        self.btn_download_steam.setToolTip(tr("btn_download_steam"))

        self.lbl_settings_title.setText(tr("settings_title"))
        self.lbl_lang_subtitle.setText(tr("sec_language"))
        self.lbl_lang_desc.setText(tr("sec_language_desc"))
        self.lbl_theme_title.setText(tr("sec_theme"))
        self.lbl_theme_desc.setText(tr("sec_theme_desc"))
        self._populate_theme_combo()

        self.lbl_folders_subtitle.setText(tr("sec_folders"))
        self.lbl_folders_desc.setText(tr("sec_folders_desc"))
        self.btn_add_folder.setText(tr("btn_add_folder"))
        self.btn_add_folder.setToolTip(tr("btn_add_folder_tip"))
        self.btn_remove_folder.setText(tr("btn_remove_folder"))
        self.btn_remove_folder.setToolTip(tr("btn_remove_folder_tip"))
        self.btn_detect_launchers.setText(tr("btn_detect_launchers"))
        self.btn_detect_launchers.setToolTip(tr("btn_detect_launchers_tip"))
        self.btn_reset_folders.setText(tr("btn_reset_folders"))
        self.btn_reset_folders.setToolTip(tr("btn_reset_folders_tip"))

        self.lbl_steam_subtitle.setText(tr("sec_steam"))
        self.lbl_path_title.setText(tr("lbl_steam_path"))
        self.lbl_path_desc.setText(tr("lbl_steam_path_desc"))
        self.btn_browse_steam.setText(tr("btn_browse"))
        self.txt_steam_path.setPlaceholderText(tr("placeholder_steam_path"))
        self.lbl_account_title.setText(tr("lbl_steam_account"))
        self.lbl_account_desc.setText(tr("lbl_steam_account_desc"))

        self.lbl_options_subtitle.setText(tr("sec_options"))
        self.lbl_art_title.setText(tr("lbl_art"))
        self.lbl_art_desc.setText(tr("lbl_art_desc"))
        self.lbl_bak_title.setText(tr("lbl_backup"))
        self.lbl_bak_desc.setText(tr("lbl_backup_desc"))
        self.lbl_auto_scan_title.setText(tr("lbl_auto_scan"))
        self.lbl_auto_scan_desc.setText(tr("lbl_auto_scan_desc"))
        self.lbl_sgdb_title.setText(tr("lbl_steamgriddb_key"))
        self.lbl_sgdb_desc.setText(tr("lbl_steamgriddb_key_desc"))
        self.txt_steamgriddb_key.setPlaceholderText(tr("placeholder_steamgriddb_key"))
        self.lbl_life_title.setText(tr("lbl_auto_steam_lifecycle"))
        self.lbl_life_desc.setText(tr("lbl_auto_steam_lifecycle_desc"))

        self.lbl_log_title.setText(tr("sec_log"))
        self.lbl_log_desc.setText(tr("sec_log_desc"))
        self.btn_clear_log.setText(tr("btn_clear_log"))
        self.btn_copy_log.setText(tr("btn_copy_log"))

        self.lbl_donate_title.setText(tr("sec_donate"))
        self.lbl_donate_desc.setText(tr("sec_donate_desc"))
        self.btn_tribute.setText(tr("btn_donate_tribute"))
        self.btn_boosty.setText(tr("btn_donate_boosty"))
        self.btn_show_crypto.setText(tr("btn_show_crypto_qr"))

        self.lbl_about_desc.setText(tr("about_desc"))
        self.btn_select_all.setText(tr("btn_select_all"))
        self.btn_deselect_all.setText(tr("btn_deselect_all"))

        # Retranslate existing game card badges & tooltips
        for rec in self._card_records:
            status_tag = rec.get("status_tag")
            icon_lbl = rec.get("icon_lbl")
            is_reg = bool(rec.get("is_registered", False))
            if isinstance(status_tag, CaptionLabel):
                status_tag.setText(tr("badge_in_library") if is_reg else tr("badge_ready_to_sync"))
            if isinstance(icon_lbl, TiltPosterLabel):
                icon_lbl.setToolTip(tr("tip_click_change_poster"))

        self.refresh_steam_status()
        self.update_sync_button_text()

    def on_auto_scan_toggled(self, checked: bool) -> None:
        self.config["auto_scan"] = checked
        save_app_config(self.config, self._config_path)
        if checked:
            if not self.poll_timer.isActive():
                self.poll_timer.start(2500)
        elif self.poll_timer.isActive():
            self.poll_timer.stop()

    def persist_settings(self, *_args) -> None:
        self.config["game_folders"] = list(self.game_folders)
        self.config["steam_path"] = self.txt_steam_path.text().strip()
        if self.cmb_steam_users.count() > 0:
            sel_user = self.cmb_steam_users.currentData()
            if sel_user:
                self.config["user_id"] = str(sel_user)
        self.config["download_artwork"] = self.sw_download_art.isChecked()
        self.config["backup_shortcuts"] = self.sw_backup.isChecked()
        self.config["auto_scan"] = self.sw_auto_scan.isChecked()
        self.config["steamgriddb_key"] = self.txt_steamgriddb_key.text().strip()
        self.config["auto_steam_lifecycle"] = self.sw_auto_steam_lifecycle.isChecked()
        self.config["language"] = str(self.cmb_language.currentData() or "auto")
        self.config["theme"] = str(self.cmb_theme.currentData() or "Auto")
        save_app_config(self.config, self._config_path)

    def on_steam_path_changed(self, text: str) -> None:
        self.populate_steam_users(text.strip())
        self.refresh_steam_status()
        self.persist_settings()

    def on_user_changed(self, _idx: int) -> None:
        self.refresh_steam_status()
        self.persist_settings()
        self.preview_scanned_games()

    # ------------------------------------------------------------------
    # Steam Status & Action Stack
    # ------------------------------------------------------------------
    def refresh_steam_status(self, steam_running_override: bool | None = None) -> None:
        steam_path = self.txt_steam_path.text().strip() or get_steam_path() or ""
        steam_installed = bool(steam_path and os.path.isdir(steam_path))

        if not steam_installed:
            self._hero_state = "not_found"
            self.steam_dot.set_running_state(False)
            self.hero_card.setStyleSheet(hero_card_stylesheet("not_found"))
            self.steam_title.setText(tr("steam_title_not_found"))
            self.steam_desc.setText(tr("desc_not_found"))
            self.status_icon.setIcon(FIF.QUESTION)
            self.status_badge.setText(tr("badge_not_found"))
            self.status_badge.setStyleSheet(badge_stylesheet("warning"))
            self.animate_set_button_mode("browse")
            self.btn_download_steam.setVisible(True)
            return

        self.btn_download_steam.setVisible(False)
        running = is_steam_running() if steam_running_override is None else steam_running_override
        self._last_steam_running = running
        self.steam_dot.set_running_state(running)

        if running:
            self._hero_state = "running"
            self.hero_card.setStyleSheet(hero_card_stylesheet("running"))
            self.steam_title.setText(tr("steam_title_running"))
            self.steam_desc.setText(tr("desc_running"))
            self.status_icon.setIcon(FIF.INFO)
            self.status_badge.setText(tr("badge_close_required"))
            self.status_badge.setStyleSheet(badge_stylesheet("danger"))
            # If Smart Steam Lifecycle is enabled, allow direct Sync even when Steam is running
            if self.sw_auto_steam_lifecycle.isChecked() and self._new_games_count > 0:
                self.animate_set_button_mode("sync")
            else:
                self.animate_set_button_mode("close")
        else:
            self._hero_state = "ready"
            self.hero_card.setStyleSheet(hero_card_stylesheet("ready"))
            self.steam_title.setText(tr("steam_title_ready"))
            self.status_icon.setIcon(FIF.ACCEPT)

            if self._scanned_games_count > 0 and self._new_games_count == 0:
                self.steam_desc.setText(tr("desc_up_to_date"))
                self.status_badge.setText(tr("badge_up_to_date"))
                self.status_badge.setStyleSheet(badge_stylesheet("success"))
                self.animate_set_button_mode("launch")
            elif self._scanned_games_count > 0 and self._new_games_count > 0:
                self.steam_desc.setText(tr("desc_ready_to_sync", count=self._new_games_count))
                self.status_badge.setText(tr("badge_ready_to_sync"))
                self.status_badge.setStyleSheet(badge_stylesheet("success"))
                self.animate_set_button_mode("sync")
            else:
                self.steam_desc.setText(tr("desc_ready_initial"))
                self.status_badge.setText(tr("badge_ready"))
                self.status_badge.setStyleSheet(badge_stylesheet("success"))
                self.animate_set_button_mode("sync")

    def animate_set_button_mode(self, mode: str) -> None:
        index_map = {"sync": 0, "close": 1, "browse": 2, "launch": 3}
        target_idx = index_map.get(mode, 0)
        if self._current_button_mode == mode and self.action_stack.currentIndex() == target_idx:
            return
        self._current_button_mode = mode

        if not self.isVisible():
            self.action_stack.setCurrentIndex(target_idx)
            return

        for attr in ("_btn_anim_out", "_btn_anim_in"):
            anim = getattr(self, attr, None)
            if anim is not None:
                try:
                    anim.finished.disconnect()
                except Exception:
                    pass
                anim.stop()

        self._btn_anim_out = QPropertyAnimation(self.action_stack_opacity, b"opacity")
        self._btn_anim_out.setDuration(120)
        self._btn_anim_out.setStartValue(self.action_stack_opacity.opacity())
        self._btn_anim_out.setEndValue(0.0)
        self._btn_anim_out.setEasingCurve(QEasingCurve.Type.OutQuad)

        def _on_fade_out() -> None:
            self.action_stack.setCurrentIndex(target_idx)
            self._btn_anim_in = QPropertyAnimation(self.action_stack_opacity, b"opacity")
            self._btn_anim_in.setDuration(150)
            self._btn_anim_in.setStartValue(0.0)
            self._btn_anim_in.setEndValue(1.0)
            self._btn_anim_in.setEasingCurve(QEasingCurve.Type.InQuad)
            self._btn_anim_in.start()

        self._btn_anim_out.finished.connect(_on_fade_out)
        self._btn_anim_out.start()

    def close_steam(self) -> None:
        if self.close_worker and self.close_worker.isRunning():
            return
        if is_gamescope_session():
            self.show_toast(
                "warning",
                title=tr("gamescope_warning_title"),
                content=tr("gamescope_warning_msg"),
                duration=6000,
            )
            return
        self.btn_close_steam.setEnabled(False)
        self.btn_close_steam.setText(tr("btn_closing_steam"))
        steam_p = self.txt_steam_path.text().strip() or None
        worker = CloseSteamWorker(steam_path=steam_p)
        self.close_worker = worker
        self._track_thread(worker)
        worker.closed.connect(self.on_steam_closed_result)
        worker.start()

    def on_steam_closed_result(self, ok: bool) -> None:
        self.btn_close_steam.setEnabled(True)
        self.btn_close_steam.setText(tr("btn_close_steam"))
        running = is_steam_running()
        self.refresh_steam_status(steam_running_override=running)
        if ok and not running:
            self.notify_steam_state_change(False)
        elif running:
            self.show_toast(
                "warning",
                title=tr("info_steam_close_fail_title"),
                content=tr("info_steam_close_fail_msg"),
                duration=4000,
            )

    def launch_steam(self) -> None:
        """Cross-platform Steam launcher (Linux Native, Flatpak Steam, macOS, Windows)."""
        steam_path = self.txt_steam_path.text().strip() or get_steam_path()
        if lifecycle_launch_steam(steam_path=steam_path):
            self.show_toast(
                "info",
                title=tr("info_launch_steam_title"),
                content=tr("info_launch_steam_msg"),
                duration=3000,
            )
        else:
            self.show_toast(
                "warning",
                title=tr("steam_title_not_found"),
                content=tr("desc_not_found"),
                duration=4000,
            )

    def open_steam_website(self) -> None:
        open_url("https://store.steampowered.com/about/")

    # ------------------------------------------------------------------
    # Folders & Users Management
    # ------------------------------------------------------------------
    def populate_steam_users(self, steam_path: str) -> None:
        self.cmb_steam_users.blockSignals(True)
        try:
            self.cmb_steam_users.clear()
            if not steam_path or not os.path.isdir(steam_path):
                return
            users = get_steam_users_info(steam_path)
            if not users:
                return
            active_id: str | None = None
            for user in users:
                if user.is_active:
                    active_id = user.account_id
                    label = (
                        f"{user.display_name} ({user.account_name}) "
                        f"[ID: {user.account_id}] {tr('account_active_suffix')}"
                    )
                else:
                    label = f"{user.display_name} ({user.account_name}) [ID: {user.account_id}]"
                self.cmb_steam_users.addItem(label, userData=user.account_id)

            saved_user = self.config.get("user_id")
            user_ids = [u.account_id for u in users]
            target = saved_user if saved_user in user_ids else active_id
            if target:
                idx = self.cmb_steam_users.findData(target)
                if idx >= 0:
                    self.cmb_steam_users.setCurrentIndex(idx)
        finally:
            self.cmb_steam_users.blockSignals(False)

    def browse_steam_dir(self) -> None:
        directory = QFileDialog.getExistingDirectory(
            self, tr("dialog_select_steam"), self.txt_steam_path.text()
        )
        if directory:
            self.txt_steam_path.setText(os.path.normpath(directory))

    def add_folder(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, tr("dialog_select_game"))
        if directory:
            norm = os.path.normpath(directory)
            existing_keys = {normalize_path_key(f) for f in self.game_folders}
            if normalize_path_key(norm) not in existing_keys:
                self.game_folders.append(norm)
                self.list_folders.addItem(norm)
                self.persist_settings()
                self.preview_scanned_games()

    def remove_folder(self) -> None:
        row = self.list_folders.currentRow()
        if row >= 0:
            item = self.list_folders.takeItem(row)
            if item and item.text() in self.game_folders:
                self.game_folders.remove(item.text())
                self.persist_settings()
                self.preview_scanned_games()

    def detect_launchers(self) -> None:
        discovered = get_default_game_folders(existing_only=True)
        existing_keys = {normalize_path_key(f) for f in self.game_folders}
        for folder in discovered:
            key = normalize_path_key(folder)
            if key not in existing_keys:
                self.game_folders.append(folder)
                self.list_folders.addItem(folder)
                existing_keys.add(key)
        self.persist_settings()
        self.preview_scanned_games()
        msg = tr("msg_launchers_detected", count=len(self.game_folders))
        self.append_log(msg)
        self.show_toast("success", title=tr("sec_folders"), content=msg, duration=3500)

    def reset_folders(self) -> None:
        self.game_folders = get_default_game_folders(existing_only=True)
        self.list_folders.clear()
        for folder in self.game_folders:
            self.list_folders.addItem(folder)
        self.persist_settings()
        self.preview_scanned_games()
        msg = tr("msg_reset_folders")
        self.append_log(msg)
        self.show_toast("info", title=tr("sec_folders"), content=msg, duration=2500)

    # ------------------------------------------------------------------
    # Game Selection & Card Rendering
    # ------------------------------------------------------------------
    def select_all_games(self) -> None:
        for rec in self._card_records:
            chk = rec.get("checkbox")
            game = rec.get("game")
            if isinstance(chk, CheckBox) and not chk.isHidden():
                chk.setChecked(True)
            if isinstance(game, DiscoveredGame) and not game.is_registered:
                game.selected = True
        self.update_sync_button_text()

    def deselect_all_games(self) -> None:
        for rec in self._card_records:
            chk = rec.get("checkbox")
            game = rec.get("game")
            if isinstance(chk, CheckBox) and not chk.isHidden():
                chk.setChecked(False)
            if isinstance(game, DiscoveredGame) and not game.is_registered:
                game.selected = False
        self.update_sync_button_text()

    def update_sync_button_text(self) -> None:
        if self.worker and self.worker.isRunning():
            self.btn_sync.setEnabled(False)
            return

        unregistered = [g for g in self._current_games if not g.is_registered]
        new_count = len(unregistered)
        selected_count = sum(1 for g in unregistered if g.selected)
        self._new_games_count = new_count if self._current_games else 0

        if self._scanned_games_count > 0 and new_count == 0:
            self.btn_sync.setEnabled(False)
            self.btn_sync.setText(tr("btn_sync_all_up_to_date"))
            self.btn_sync.setToolTip(tr("btn_sync_all_up_to_date"))
        elif self._scanned_games_count > 0 and new_count > 0:
            self.btn_sync.setEnabled(selected_count > 0)
            self.btn_sync.setText(
                tr("btn_sync_count", count=selected_count) if selected_count > 0 else tr("btn_sync")
            )
            self.btn_sync.setToolTip(tr("btn_sync_tip"))
        else:
            self.btn_sync.setEnabled(True)
            self.btn_sync.setText(tr("btn_sync"))
            self.btn_sync.setToolTip(tr("btn_sync_tip"))

        if self._scanned_games_count > 0:
            self.lbl_games_title.setText(tr("games_title_count", count=self._scanned_games_count))
        else:
            self.lbl_games_title.setText(tr("games_title_scanning"))

        self.btn_select_all.setVisible(new_count > 0)
        self.btn_select_all.setEnabled(new_count > 0)
        self.btn_deselect_all.setVisible(new_count > 0)
        self.btn_deselect_all.setEnabled(new_count > 0)

    def preview_scanned_games(self) -> None:
        if (self.scan_worker and self.scan_worker.isRunning()) or (
            self.worker and self.worker.isRunning()
        ):
            return
        if len(self._pixmap_cache) > 200:
            self._pixmap_cache.clear()
        self.lbl_games_title.setText(tr("games_title_scanning"))
        self.steam_dot.set_pulsing(True)

        steam_path = self.txt_steam_path.text().strip() or get_steam_path()
        user_id = self.cmb_steam_users.currentData() or (
            get_active_steam_user(steam_path) if steam_path else None
        )

        worker = ScanWorker(
            game_folders=self.game_folders,
            steam_path=steam_path,
            user_id=str(user_id) if user_id else None,
        )
        self.scan_worker = worker
        self._track_thread(worker)
        worker.scan_finished.connect(self.on_scan_finished)
        worker.start()

    def on_scan_finished(
        self,
        games: list[DiscoveredGame],
        existing_exes: set[str],
        covers_map: dict[str, str],
    ) -> None:
        self.steam_dot.set_pulsing(False, delayed=True)
        self.clear_game_cards()
        self._scanned_games_count = len(games)
        self._current_games = list(games)

        if not games:
            self._new_games_count = 0
            self.update_sync_button_text()
            self.refresh_steam_status()
            self._render_empty_state_card()
            return

        for game in games:
            game.is_registered = normalize_path_key(game.exe_path) in existing_exes
            game.selected = not game.is_registered
            game.cover_path = covers_map.get(game.exe_path)
            self.add_game_card(game)

        self._new_games_count = sum(1 for g in games if not g.is_registered)
        self.update_sync_button_text()
        self.refresh_steam_status()

    def _render_empty_state_card(self) -> None:
        empty_card = SimpleCardWidget(self.games_container)
        empty_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        empty_layout = QVBoxLayout(empty_card)
        empty_layout.setContentsMargins(24, 32, 24, 32)
        empty_layout.setSpacing(12)
        empty_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        empty_icon = TitleLabel("🎮", empty_card)
        empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(empty_icon)

        empty_title = StrongBodyLabel(tr("games_empty_title"), empty_card)
        empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_title.setWordWrap(True)
        empty_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        empty_layout.addWidget(empty_title)

        empty_desc = CaptionLabel(tr("games_empty_desc"), empty_card)
        empty_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_desc.setWordWrap(True)
        empty_desc.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        empty_layout.addWidget(empty_desc)

        btn_pick = PushButton(tr("btn_pick_folder"), empty_card, FIF.FOLDER)
        btn_pick.setFixedSize(220, 36)
        btn_pick.clicked.connect(self.add_folder)
        empty_layout.addWidget(btn_pick, alignment=Qt.AlignmentFlag.AlignCenter)

        self.games_layout.addWidget(empty_card, 0, 0, 1, 1)

    def _sync_cover_to_steam_grid(
        self,
        game: DiscoveredGame,
        cover_path: str,
        steam_path: str,
        user_id: str | None = None,
    ) -> None:
        try:
            uid = user_id or get_active_steam_user(steam_path)
            if not uid or not is_safe_steam_user_id(uid):
                return
            grid_dir = os.path.join(steam_path, "userdata", str(uid), "config", "grid")
            os.makedirs(grid_dir, exist_ok=True)
            grid_id, _, grid_id_64 = calculate_steam_ids(game.exe_path, game.clean_name)
            p_dest = os.path.join(grid_dir, f"{grid_id}p.png")
            if not is_safe_grid_path(p_dest, grid_dir):
                return
            with open(cover_path, "rb") as fh:
                raw_bytes = fh.read()
            if convert_and_save_image(raw_bytes, p_dest, is_logo=False):
                p_dest_64 = os.path.join(grid_dir, f"{grid_id_64}p.png")
                if is_safe_grid_path(p_dest_64, grid_dir):
                    copy_or_link_64bit(p_dest, p_dest_64)
        except Exception as exc:
            logger.warning("Failed to sync cover to Steam grid: %s", exc)

    def add_game_card(self, game: DiscoveredGame) -> None:
        exe_key = normalize_path_key(game.exe_path)
        if exe_key and exe_key in self._displayed_cards:
            return
        if exe_key:
            self._displayed_cards.add(exe_key)

        card = SimpleCardWidget(self.games_container)
        c_layout = QHBoxLayout(card)
        c_layout.setContentsMargins(14, 10, 14, 10)
        c_layout.setSpacing(14)

        chk_select = CheckBox(card)
        sp = chk_select.sizePolicy()
        sp.setRetainSizeWhenHidden(True)
        chk_select.setSizePolicy(sp)
        if game.is_registered:
            chk_select.setChecked(False)
            chk_select.hide()
            game.selected = False
        else:
            chk_select.show()
            chk_select.setChecked(game.selected)

        def _on_toggled(checked: bool, g: DiscoveredGame = game) -> None:
            g.selected = checked
            self.update_sync_button_text()

        chk_select.toggled.connect(_on_toggled)

        icon_lbl = TiltPosterLabel(card)
        icon_lbl.setToolTip(tr("tip_click_change_poster"))

        cover_path = game.custom_cover_path or game.cover_path
        self._set_poster_pixmap(icon_lbl, cover_path)
        rgb = get_cover_accent_color(cover_path) if cover_path else None
        card.setStyleSheet(card_stylesheet(accent_rgb=rgb))

        record: dict[str, object] = {
            "card": card,
            "game": game,
            "checkbox": chk_select,
            "icon_lbl": icon_lbl,
            "cover_path": cover_path,
            "is_registered": game.is_registered,
        }

        def _on_poster_clicked(
            g: DiscoveredGame = game,
            lbl: TiltPosterLabel = icon_lbl,
            crd: SimpleCardWidget = card,
            rec: dict[str, object] = record,
        ) -> None:
            steam_p = self.txt_steam_path.text().strip() or get_steam_path()
            sgdb_k = self.txt_steamgriddb_key.text().strip()
            dlg = CoverSelectorDialog(
                clean_name=g.clean_name,
                game_folder=g.folder_path,
                steam_path=steam_p,
                sgdb_key=sgdb_k,
                parent=self,
            )
            if dlg.exec():
                chosen = dlg.get_selected_cover_path()
                if chosen and os.path.isfile(chosen):
                    g.custom_cover_path = chosen
                    g.cover_path = chosen
                    rec["cover_path"] = chosen
                    self._set_poster_pixmap(lbl, chosen)
                    crd.setStyleSheet(card_stylesheet(accent_rgb=get_cover_accent_color(chosen)))
                    if g.is_registered and steam_p:
                        uid = self.cmb_steam_users.currentData()
                        self._sync_cover_to_steam_grid(
                            g, chosen, steam_p, str(uid) if uid else None
                        )
                    self.show_toast(
                        "success",
                        title=tr("toast_poster_updated", name=g.clean_name),
                        content=os.path.basename(chosen),
                        duration=3000,
                    )
                else:
                    self.show_toast(
                        "warning",
                        title=tr("toast_cover_error_title"),
                        content=tr("toast_cover_error_msg"),
                        duration=3500,
                    )

        icon_lbl.clicked.connect(_on_poster_clicked)

        info_col = QVBoxLayout()
        info_col.setSpacing(4)
        info_col.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        title = StrongBodyLabel(game.clean_name, card)
        title.setWordWrap(True)
        title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        info_col.addWidget(title)

        size_str = format_file_size(game.exe_size) if game.exe_size else ""
        parts = [p for p in (game.source, game.folder_path, game.exe_name, size_str) if p]
        path_label = CaptionLabel(" • ".join(parts), card)
        path_label.setWordWrap(True)
        path_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        path_label.setStyleSheet(subtitle_stylesheet())
        path_label.setToolTip(
            tr(
                "tip_game_details",
                exe=game.exe_path,
                folder=game.folder_path,
                size=size_str or "N/A",
            )
        )
        info_col.addWidget(path_label)
        record["path_label"] = path_label

        meta_col = QHBoxLayout()
        meta_col.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        meta_col.setSpacing(10)

        status_tag = CaptionLabel(
            tr("badge_in_library") if game.is_registered else tr("badge_ready_to_sync"),
            card,
        )
        status_tag.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        status_tag.setStyleSheet(badge_stylesheet("success" if game.is_registered else "info"))
        meta_col.addWidget(status_tag)
        record["status_tag"] = status_tag

        btn_open = TransparentToolButton(FIF.FOLDER, card)
        btn_open.setFixedSize(32, 32)
        btn_open.setToolTip(tr("tip_open_folder", folder=game.folder_path))
        btn_open.clicked.connect(lambda _c=False, p=game.folder_path: open_directory(p))
        meta_col.addWidget(btn_open)

        c_layout.addWidget(chk_select)
        c_layout.addWidget(icon_lbl)
        c_layout.addLayout(info_col, 1)
        c_layout.addLayout(meta_col)

        self._card_records.append(record)
        self.games_layout.addWidget(card, self._game_card_count, 0)
        self._game_card_count += 1

    def _set_poster_pixmap(self, lbl: TiltPosterLabel, cover_path: str | None) -> None:
        if cover_path and os.path.isfile(cover_path):
            scaled = self._pixmap_cache.get(cover_path)
            if scaled is None:
                pix = QPixmap(cover_path)
                if not pix.isNull():
                    scaled = make_cropped_thumb(pix, 160, 240)
                    if len(self._pixmap_cache) >= 120:
                        self._pixmap_cache.pop(next(iter(self._pixmap_cache)), None)
                    self._pixmap_cache[cover_path] = scaled
            if scaled is not None:
                lbl.setPixmap(scaled)
                return
        lbl.setText("🎮")

    def clear_game_cards(self) -> None:
        self._game_card_count = 0
        self._scanned_games_count = 0
        self._new_games_count = -1
        self._current_games = []
        self._card_records.clear()
        self._displayed_cards.clear()
        self._pixmap_cache.clear()
        self.update_sync_button_text()

        for idx in reversed(range(self.games_layout.count())):
            item = self.games_layout.itemAt(idx)
            if item and item.widget():
                taken = self.games_layout.takeAt(idx)
                widget = taken.widget() if taken is not None else None
                if widget is not None:
                    widget.deleteLater()

    # ------------------------------------------------------------------
    # Synchronization Execution
    # ------------------------------------------------------------------
    def start_sync(self) -> None:
        if self.worker and self.worker.isRunning():
            return

        if self.scan_worker and self.scan_worker.isRunning():
            self.scan_worker.cancel()
            self.scan_worker.wait(500)

        auto_lifecycle = self.sw_auto_steam_lifecycle.isChecked()
        running = is_steam_running()

        if running and not auto_lifecycle:
            self.show_toast(
                "error",
                title=tr("info_steam_running_title"),
                content=tr("info_steam_running_msg"),
                duration=4000,
            )
            return

        if running and auto_lifecycle and is_gamescope_session():
            self.show_toast(
                "warning",
                title=tr("gamescope_warning_title"),
                content=tr("gamescope_warning_msg"),
                duration=6000,
            )
            return

        # CRITICAL FIX: Snapshot selected games (with custom_cover_path!) BEFORE touching UI
        selected_snapshot: list[DiscoveredGame] | None = None
        if self._current_games:
            selected_snapshot = [
                g for g in self._current_games if not g.is_registered and g.selected
            ]
            if not selected_snapshot:
                self.show_toast(
                    "info",
                    title=tr("info_sync_up_to_date_title"),
                    content=tr("info_sync_up_to_date_msg"),
                    duration=4000,
                )
                return

        self.btn_sync.setEnabled(False)
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)
        self.steam_dot.set_pulsing(True)

        steam_path = self.txt_steam_path.text().strip() or None
        user_id = self.cmb_steam_users.currentData()
        options = SyncOptions(
            game_folders=list(self.game_folders),
            steam_path=steam_path,
            steam_user_id=str(user_id) if user_id else None,
            download_artwork=self.sw_download_art.isChecked(),
            backup_shortcuts=self.sw_backup.isChecked(),
            steamgriddb_key=self.txt_steamgriddb_key.text().strip(),
            auto_steam_lifecycle=auto_lifecycle,
            restart_steam=True,
            include_launchers=True,
            selected_games=selected_snapshot,
        )

        worker = SyncWorker(options)
        self.worker = worker
        self._track_thread(worker)
        worker.progress_changed.connect(self.on_progress)
        worker.log_message.connect(self.append_log)
        worker.sync_finished.connect(self.on_sync_finished)
        worker.start()

    def on_progress(self, current: int, total: int, status_text: str) -> None:
        pct = int((current / total) * 100) if total > 0 else 0
        self.progress_bar.setValue(pct)
        self.steam_desc.setText(f"[{pct}%] {status_text}")

    def on_sync_finished(self, report: SyncReport) -> None:
        self.steam_dot.set_pulsing(False)
        self.progress_bar.setVisible(False)
        self.btn_sync.setEnabled(True)

        if report.success:
            if report.games_added == 0 and report.art_downloaded == 0:
                self.show_toast(
                    "info",
                    title=tr("info_sync_up_to_date_title"),
                    content=tr("info_sync_up_to_date_msg"),
                    duration=4500,
                )
            else:
                self.show_toast(
                    "success",
                    title=tr("info_sync_success_title"),
                    content=tr(
                        "info_sync_success_msg",
                        added=report.games_added,
                        downloaded=report.art_downloaded,
                    ),
                    duration=5000,
                )
            self.refresh_steam_status()
            self.preview_scanned_games()
        else:
            err_msg = report.message or tr("info_sync_error_msg")
            self.show_toast(
                "error",
                title=tr("info_sync_error_title"),
                content=err_msg,
                duration=6000,
            )
            self.refresh_steam_status()

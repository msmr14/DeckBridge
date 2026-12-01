"""Isolated headless PyQt6 GUI tests covering regressions, themes, i18n, and threads."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"

import pytest

from deckbridge.core.i18n import LANGUAGES
from deckbridge.core.models import DiscoveredGame
from deckbridge.gui.app import (
    configure_high_dpi,
    ensure_qfluentwidgets_alive,
    get_or_create_qapp,
    run_self_test,
)
from deckbridge.gui.dialogs import CRYPTO_WALLETS, CryptoDonationDialog
from deckbridge.gui.main_window import MainWindow


@pytest.fixture(scope="module")
def qapp():
    configure_high_dpi()
    app = get_or_create_qapp(["DeckBridge-Test"])
    ensure_qfluentwidgets_alive(app)
    return app


def _make_window(tmp_path: Path, qapp) -> MainWindow:
    cfg_path = tmp_path / "config.json"
    win = MainWindow(config_path=cfg_path, auto_start_scan=False)
    win.show()
    qapp.processEvents()
    return win


def test_main_window_layout_no_horizontal_overflow_and_frameless(tmp_path: Path, qapp) -> None:
    win = _make_window(tmp_path, qapp)
    try:
        assert win.windowTitle() == "DeckBridge"
        assert win.minimumSize().width() >= 760
        assert win.minimumSize().height() >= 520

        # updateFrameless must never raise TypeError/AttributeError on Unix or Windows
        win.updateFrameless()

        for iface, scroll, name in (
            (win.home_interface, win.home_scroll, "Home"),
            (win.settings_interface, win.settings_scroll, "Settings"),
        ):
            win.switchTo(iface)
            qapp.processEvents()
            for w, h in ((860, 620), (760, 520)):
                win.resize(w, h)
                qapp.processEvents()
                assert scroll.widget().width() <= scroll.viewport().width(), (
                    f"Horizontal overflow in {name} at {w}x{h}"
                )
    finally:
        win.close()
        qapp.processEvents()


def test_start_sync_preserves_checkbox_selection_and_custom_covers(tmp_path: Path, qapp) -> None:
    """Regression test: start_sync must NOT wipe _current_games before snapshotting selection."""
    win = _make_window(tmp_path, qapp)
    try:
        g1 = DiscoveredGame(
            name="Hades II",
            exe_path=str(tmp_path / "Hades2.exe"),
            start_dir=str(tmp_path),
            custom_cover_path=str(tmp_path / "custom_hades.png"),
        )
        g2 = DiscoveredGame(
            name="Cyberpunk 2077",
            exe_path=str(tmp_path / "Cyberpunk2077.exe"),
            start_dir=str(tmp_path),
        )
        win.on_scan_finished([g1, g2], set(), {})
        qapp.processEvents()

        # Deselect game 2 via its card checkbox
        win._card_records[1]["checkbox"].setChecked(False)  # type: ignore[union-attr]
        qapp.processEvents()
        assert g1.selected is True
        assert g2.selected is False

        captured_options = {}

        class _FakeSyncWorker:
            def __init__(self, options):
                captured_options["options"] = options
                self.progress_changed = MagicMock()
                self.log_message = MagicMock()
                self.sync_finished = MagicMock()
                self.finished = MagicMock()

            def isRunning(self) -> bool:
                return False

            def start(self) -> None:
                pass

            def cancel(self) -> None:
                pass

            def wait(self, _ms: int = 0) -> bool:
                return True

            def deleteLater(self) -> None:
                pass

        with (
            patch("deckbridge.gui.main_window.is_steam_running", return_value=False),
            patch("deckbridge.gui.main_window.SyncWorker", _FakeSyncWorker),
        ):
            win.start_sync()

        opts = captured_options["options"]
        assert opts.selected_games is not None
        assert len(opts.selected_games) == 1
        assert opts.selected_games[0].clean_name == "Hades II"
        assert opts.selected_games[0].custom_cover_path == str(tmp_path / "custom_hades.png")
    finally:
        win.close()
        qapp.processEvents()


def test_launch_steam_uses_cross_platform_lifecycle_launcher(tmp_path: Path, qapp) -> None:
    """Regression test: launch_steam must delegate to lifecycle_launch_steam (not win-only steam.exe)."""
    win = _make_window(tmp_path, qapp)
    try:
        with patch("deckbridge.gui.main_window.lifecycle_launch_steam", return_value=True) as mock_launch:
            win.launch_steam()
        assert mock_launch.call_count == 1
    finally:
        win.close()
        qapp.processEvents()


def test_theme_and_language_switching_and_crypto_dialog(tmp_path: Path, qapp) -> None:
    win = _make_window(tmp_path, qapp)
    try:
        g1 = DiscoveredGame(
            name="Spider-Man",
            exe_path=str(tmp_path / "SpiderMan.exe"),
            start_dir=str(tmp_path),
        )
        win.on_scan_finished([g1], set(), {})
        qapp.processEvents()

        # Cycle Dark, Light, Auto themes
        for idx in range(win.cmb_theme.count()):
            win.cmb_theme.setCurrentIndex(idx)
            qapp.processEvents()

        # Cycle all 7 languages
        for lang_code in LANGUAGES:
            idx = win.cmb_language.findData(lang_code)
            if idx >= 0:
                win.cmb_language.setCurrentIndex(idx)
                qapp.processEvents()

        # Crypto donation dialog opens and cycles wallets cleanly without timer crashes
        dlg = CryptoDonationDialog(win)
        for w_idx in range(len(CRYPTO_WALLETS)):
            dlg.cmb_coin.setCurrentIndex(w_idx)
            qapp.processEvents()
            assert dlg.txt_addr.text() == CRYPTO_WALLETS[w_idx]["address"]
        dlg.btn_copy.click()
        dlg.close()
        qapp.processEvents()
    finally:
        win.close()
        qapp.processEvents()


def test_gui_self_test_smoke() -> None:
    assert run_self_test() == 0

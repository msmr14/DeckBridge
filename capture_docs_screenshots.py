#!/usr/bin/env python3
"""Automated screenshot generator for DeckBridge documentation."""

from __future__ import annotations

import os
import tempfile
import time

from qfluentwidgets import Theme, setTheme

from deckbridge.core.artwork import safe_requests_get
from deckbridge.core.i18n import I18NManager
from deckbridge.core.models import DiscoveredGame
from deckbridge.gui.app import configure_high_dpi, get_or_create_qapp
from deckbridge.gui.dialogs import CryptoDonationDialog
from deckbridge.gui.main_window import MainWindow


def capture_all() -> None:
    configure_high_dpi()
    app = get_or_create_qapp()
    setTheme(Theme.DARK)

    with tempfile.TemporaryDirectory(prefix="deckbridge_docs_") as tmpdir:
        win = MainWindow(config_path=os.path.join(tmpdir, "config.json"), auto_start_scan=False)
        win.resize(940, 780)
        I18NManager.instance().set_language("en")
        win.retranslate_ui()

        covers_dir = os.path.join(tmpdir, "covers")
        os.makedirs(covers_dir, exist_ok=True)

        apps = [
            (1091500, "Cyberpunk 2077", r"C:\Games\Cyberpunk 2077\bin\x64", "Cyberpunk2077.exe", 64.2, True),
            (1086940, "Baldur's Gate 3", r"D:\Games\Baldurs Gate 3\bin", "bg3_dx11.exe", 122.4, True),
            (1245620, "ELDEN RING", r"C:\Games\ELDEN RING\Game", "eldenring.exe", 48.6, False),
            (1145350, "Hades II", r"C:\Games\Hades II", "Hades2.exe", 8.5, False),
        ]

        sample_games: list[DiscoveredGame] = []
        covers_map: dict[str, str] = {}
        existing: set[str] = set()
        for appid, name, folder, exe, size_gb, is_reg in apps:
            c_path = os.path.join(covers_dir, f"{appid}.jpg")
            url = f"https://shared.cloudflare.steamstatic.com/store_item_assets/steam/apps/{appid}/library_600x900_2x.jpg"
            resp = safe_requests_get(url)
            if resp and resp.status_code == 200:
                with open(c_path, "wb") as fh:
                    fh.write(resp.content)
            exe_path = os.path.join(folder, exe)
            game = DiscoveredGame(
                name=name,
                clean_name=name,
                exe_path=exe_path,
                start_dir=folder,
                folder_path=folder,
                exe_name=exe,
                exe_size=int(size_gb * 1024 * 1024 * 1024),
                is_registered=is_reg,
                selected=not is_reg,
            )
            sample_games.append(game)
            if os.path.isfile(c_path):
                covers_map[game.exe_path] = c_path
            if is_reg:
                existing.add(os.path.normcase(os.path.normpath(game.exe_path)))

        win.on_scan_finished(sample_games, existing, covers_map)
        win.show()
        for _ in range(10):
            app.processEvents()
            time.sleep(0.02)

        os.makedirs("docs/screenshots", exist_ok=True)
        win.grab().save("docs/screenshots/library_view.png")

        win.switchTo(win.settings_interface)
        for _ in range(10):
            app.processEvents()
            time.sleep(0.02)
        win.grab().save("docs/screenshots/settings_view.png")

        dlg = CryptoDonationDialog(parent=win, default_coin_idx=0)
        dlg.show()
        for _ in range(10):
            app.processEvents()
            time.sleep(0.02)
        dlg.grab().save("docs/screenshots/crypto_wallets_dialog.png")
        dlg.close()

        win.close()
        app.processEvents()


if __name__ == "__main__":
    capture_all()

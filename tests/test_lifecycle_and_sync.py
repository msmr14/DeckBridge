"""Tests for Steam lifecycle, clean subprocess env, and unified 2-phase sync engine."""

from __future__ import annotations

import io
import os
import stat
import sys
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from deckbridge.core.models import DiscoveredGame, SyncOptions
from deckbridge.core.platform_utils import get_clean_subprocess_env
from deckbridge.core.steam_lifecycle import get_steam_users_info, is_gamescope_session
from deckbridge.core.sync_engine import run_synchronization
from deckbridge.core.vdf_store import load_shortcuts_vdf, save_shortcuts_vdf


def _setup_mock_steam(tmp_path: Path) -> tuple[Path, str, Path, Path]:
    steam_dir = tmp_path / "Steam"
    user_id = "12345678"
    config_dir = steam_dir / "userdata" / user_id / "config"
    grid_dir = config_dir / "grid"
    grid_dir.mkdir(parents=True)
    (steam_dir / "config").mkdir(parents=True, exist_ok=True)
    shortcuts_path = config_dir / "shortcuts.vdf"

    save_shortcuts_vdf(
        str(shortcuts_path),
        {
            "shortcuts": {
                "0": {
                    "appid": -100,
                    "AppName": "Existing Game",
                    "Exe": '"/old/existing.exe"',
                    "StartDir": '"/old"',
                }
            }
        },
    )
    return steam_dir, user_id, shortcuts_path, grid_dir


def test_clean_subprocess_env_restores_ld_library_path_and_strips_qt(monkeypatch) -> None:
    if sys.platform == "win32":
        return
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEI123:/usr/lib")
    monkeypatch.setenv("DECKBRIDGE_ORIG_LD_LIBRARY_PATH", "/usr/local/lib")
    monkeypatch.setenv("QT_PLUGIN_PATH", "/usr/lib/qt5/plugins")
    monkeypatch.setenv("QT_STYLE_OVERRIDE", "breeze")
    monkeypatch.setenv("APPDIR", "/tmp/.mount_DeckBridge")

    cleaned = get_clean_subprocess_env()
    assert cleaned["LD_LIBRARY_PATH"] == "/usr/local/lib"
    assert "DECKBRIDGE_ORIG_LD_LIBRARY_PATH" not in cleaned
    assert "QT_PLUGIN_PATH" not in cleaned
    assert "QT_STYLE_OVERRIDE" not in cleaned
    assert "APPDIR" not in cleaned

    # When original LD_LIBRARY_PATH was empty, remove LD_LIBRARY_PATH completely
    monkeypatch.setenv("DECKBRIDGE_ORIG_LD_LIBRARY_PATH", "")
    cleaned_empty = get_clean_subprocess_env()
    assert "LD_LIBRARY_PATH" not in cleaned_empty


def test_loginusers_multi_user_case_insensitive_detection(tmp_path: Path) -> None:
    steam_dir = tmp_path / "Steam"
    (steam_dir / "config").mkdir(parents=True)
    (steam_dir / "userdata" / "1001" / "config").mkdir(parents=True)
    (steam_dir / "userdata" / "2002" / "config").mkdir(parents=True)

    sid64_1 = str(76561197960265728 + 1001)
    sid64_2 = str(76561197960265728 + 2002)
    (steam_dir / "config" / "loginusers.vdf").write_text(
        f'''"USERS"
{{
    "{sid64_1}"
    {{
        "AccountName" "alpha"
        "PersonaName" "AlphaPlayer"
        "MostRecent" "0"
        "Timestamp" "1000"
    }}
    "{sid64_2}"
    {{
        "accountname" "beta"
        "personaname" "BetaPlayer"
        "mostrecent" "1"
        "timestamp" "2000"
    }}
}}
''',
        encoding="utf-8",
    )

    users = get_steam_users_info(str(steam_dir))
    assert len(users) == 2
    assert users[0].account_id == "2002"
    assert users[0].is_active is True
    assert users[0].persona_name == "BetaPlayer"


def test_unified_2phase_sync_merges_fresh_vdf_after_steam_shutdown_and_single_backup(
    tmp_path: Path,
) -> None:
    steam_dir, user_id, shortcuts_path, grid_dir = _setup_mock_steam(tmp_path)

    game_dir = tmp_path / "Games" / "Hades II"
    game_dir.mkdir(parents=True)
    exe_file = game_dir / "Hades2.exe"
    exe_file.write_bytes(b"MZ" + b"\x00" * 4096)

    custom_poster = tmp_path / "custom.png"
    buf = io.BytesIO()
    img = Image.new("RGB", (600, 900), (40, 120, 200))
    for x in range(0, 600, 10):
        img.putpixel((x, x), (255, 255, 255))
    img.save(buf, format="PNG")
    custom_poster.write_bytes(buf.getvalue())

    selected_game = DiscoveredGame(
        name="Hades II",
        exe_path=str(exe_file),
        start_dir=str(game_dir),
        source="GOG",
        launch_options="--vulkan",
        custom_cover_path=str(custom_poster),
    )

    steam_state = {"running": True}
    relaunch_args: dict[str, object] = {}

    def _mock_close(steam_path=None, timeout_sec=12.0):
        # Simulate Steam writing a user edit to shortcuts.vdf right as it exits!
        vdf_data = load_shortcuts_vdf(str(shortcuts_path))
        vdf_data["shortcuts"]["1"] = {
            "appid": -200,
            "AppName": "Steam Edited During Session",
            "Exe": '"/steam/edited.exe"',
            "StartDir": '"/steam"',
        }
        save_shortcuts_vdf(str(shortcuts_path), vdf_data)
        steam_state["running"] = False
        return True

    def _mock_launch(steam_path=None, big_picture=False):
        relaunch_args["called"] = True
        relaunch_args["big_picture"] = big_picture
        return True

    with (
        patch("deckbridge.core.sync_engine.is_steam_running", side_effect=lambda: steam_state["running"]),
        patch("deckbridge.core.sync_engine.is_steam_fully_closed", side_effect=lambda: not steam_state["running"]),
        patch("deckbridge.core.sync_engine.is_big_picture_mode_running", return_value=True),
        patch("deckbridge.core.sync_engine.is_gamescope_session", return_value=False),
        patch("deckbridge.core.sync_engine.safe_close_steam", side_effect=_mock_close),
        patch("deckbridge.core.sync_engine.launch_steam", side_effect=_mock_launch),
        patch("deckbridge.core.sync_engine.search_steam_store_appid", return_value=None),
        patch("deckbridge.core.artwork.safe_requests_get", return_value=None),
    ):
        opts = SyncOptions(
            game_folders=[str(tmp_path / "Games")],
            steam_path=str(steam_dir),
            steam_user_id=user_id,
            download_artwork=True,
            backup_shortcuts=True,
            auto_steam_lifecycle=True,
            restart_steam=True,
            selected_games=[selected_game],
        )
        report = run_synchronization(opts)

    assert report.success is True
    assert report.games_added == 1
    assert report.was_restarted is True
    assert relaunch_args == {"called": True, "big_picture": True}

    # Verify fresh merge preserved Steam's own shutdown edit AND added Hades II with tags/options
    final_vdf = load_shortcuts_vdf(str(shortcuts_path))
    names = {v["AppName"] for v in final_vdf["shortcuts"].values()}
    assert names == {"Existing Game", "Steam Edited During Session", "Hades II"}

    hades_entry = next(v for v in final_vdf["shortcuts"].values() if v["AppName"] == "Hades II")
    assert hades_entry["LaunchOptions"] == "--vulkan"
    assert hades_entry["tags"]["0"] == "GOG"

    # Single backup only (no .bak.1 from double rotation!)
    assert (shortcuts_path.parent / "shortcuts.vdf.bak").is_file()
    assert not (shortcuts_path.parent / "shortcuts.vdf.bak.1").exists()

    # Custom poster committed to grid dir
    assert (grid_dir / f"{selected_game.grid_id}p.png").is_file()

    # On Unix, .exe must NOT be blindly chmod +x
    if sys.platform != "win32":
        assert not (os.stat(exe_file).st_mode & stat.S_IXUSR)


def test_sync_respects_backup_disabled_and_gamescope_guard(tmp_path: Path, monkeypatch) -> None:
    steam_dir, user_id, shortcuts_path, _ = _setup_mock_steam(tmp_path)

    game_dir = tmp_path / "Games" / "Celeste"
    game_dir.mkdir(parents=True)
    exe = game_dir / "Celeste.x86_64"
    exe.write_bytes(b"\x7fELF" + b"\x00" * 2048)

    # 1. Gamescope guard blocks auto-lifecycle shutdown
    if sys.platform != "win32":
        monkeypatch.setenv("GAMESCOPE_WAYLAND_DISPLAY", "gamescope-0")
        assert is_gamescope_session() is True
        with patch("deckbridge.core.sync_engine.is_steam_running", return_value=True):
            rep = run_synchronization(
                SyncOptions(
                    game_folders=[str(tmp_path / "Games")],
                    steam_path=str(steam_dir),
                    steam_user_id=user_id,
                    download_artwork=False,
                    auto_steam_lifecycle=True,
                )
            )
        assert rep.success is False
        assert rep.gamescope_blocked is True
        monkeypatch.delenv("GAMESCOPE_WAYLAND_DISPLAY", raising=False)

    # 2. backup_shortcuts=False must NOT create .bak
    with (
        patch("deckbridge.core.sync_engine.is_steam_running", return_value=False),
        patch("deckbridge.core.sync_engine.is_steam_fully_closed", return_value=True),
    ):
        rep2 = run_synchronization(
            SyncOptions(
                game_folders=[str(tmp_path / "Games")],
                steam_path=str(steam_dir),
                steam_user_id=user_id,
                download_artwork=False,
                backup_shortcuts=False,
                include_launchers=False,
            )
        )
    assert rep2.success is True
    assert rep2.games_added == 1
    assert not (shortcuts_path.parent / "shortcuts.vdf.bak").exists()


def test_cli_dry_run_end_to_end(tmp_path: Path) -> None:
    from deckbridge.cli import main as cli_main

    steam_dir, user_id, _, _ = _setup_mock_steam(tmp_path)
    games_dir = tmp_path / "Games"
    (games_dir / "Half-Life 2").mkdir(parents=True)
    (games_dir / "Half-Life 2" / "hl2.exe").write_bytes(b"MZ" + b"\x00" * 2048)

    with patch("deckbridge.core.sync_engine.is_steam_running", return_value=False):
        exit_code = cli_main(
            [
                str(games_dir),
                "--steam-path",
                str(steam_dir),
                "--user-id",
                user_id,
                "--dry-run",
                "--no-launchers",
            ]
        )
    assert exit_code == 0

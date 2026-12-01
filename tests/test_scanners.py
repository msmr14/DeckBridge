"""Tests for Standalone, Epic, GOG (.info), Heroic, and Lutris game scanners."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from unittest.mock import patch

from deckbridge.core.scanners.epic import scan_epic_games
from deckbridge.core.scanners.gog import scan_gog_info_in_dir
from deckbridge.core.scanners.heroic import scan_heroic_games
from deckbridge.core.scanners.lutris import scan_lutris_games
from deckbridge.core.scanners.standalone import scan_standalone_games


def test_epic_scanner_filters_launcher_and_discovers_games(tmp_path: Path) -> None:
    manifests = tmp_path / "Manifests"
    manifests.mkdir()

    game_dir = tmp_path / "Control"
    game_dir.mkdir()
    game_exe = game_dir / "Control.exe"
    game_exe.write_bytes(b"MZ" + b"\x00" * 4096)

    launcher_dir = tmp_path / "Epic Games" / "Launcher"
    launcher_dir.mkdir(parents=True)
    (launcher_dir / "EpicGamesLauncher.exe").write_bytes(b"MZ" + b"\x00" * 1024)

    (manifests / "game.item").write_text(
        json.dumps(
            {
                "DisplayName": "Control Ultimate Edition",
                "InstallLocation": str(game_dir),
                "LaunchExecutable": "Control.exe",
                "AppName": "Calluna",
            }
        ),
        encoding="utf-8",
    )
    (manifests / "launcher.item").write_text(
        json.dumps(
            {
                "DisplayName": "Epic Games Launcher",
                "InstallLocation": str(launcher_dir),
                "LaunchExecutable": "EpicGamesLauncher.exe",
                "AppName": "Launcher",
            }
        ),
        encoding="utf-8",
    )

    games = scan_epic_games(str(manifests))
    assert len(games) == 1
    assert games[0].clean_name == "Control Ultimate Edition"
    assert games[0].source == "Epic Games"


def test_gog_info_cross_platform_scanner(tmp_path: Path) -> None:
    gog_game = tmp_path / "Cyberpunk 2077"
    bin_dir = gog_game / "bin" / "x64"
    bin_dir.mkdir(parents=True)
    exe = bin_dir / "Cyberpunk2077.exe"
    exe.write_bytes(b"MZ" + b"\x00" * 8192)

    (gog_game / "goggame-1423049311.info").write_text(
        json.dumps(
            {
                "gameId": "1423049311",
                "name": "Cyberpunk 2077",
                "playTasks": [
                    {
                        "category": "game",
                        "isPrimary": True,
                        "path": "bin/x64/Cyberpunk2077.exe",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    games = scan_gog_info_in_dir(str(tmp_path))
    assert len(games) == 1
    assert games[0].clean_name == "Cyberpunk 2077"
    assert games[0].exe_name == "Cyberpunk2077.exe"
    assert games[0].source == "GOG"


def test_heroic_scanner_discovers_gog_and_epic_and_skips_dlc(tmp_path: Path) -> None:
    cfg = tmp_path / "heroic"
    (cfg / "gog_store").mkdir(parents=True)
    (cfg / "legendaryConfig" / "legendary").mkdir(parents=True)

    g1 = tmp_path / "HollowKnight"
    g1.mkdir()
    (g1 / "hollow_knight.x86_64").write_bytes(b"\x7fELF" + b"\x00" * 4096)

    g2 = tmp_path / "AlanWake2"
    g2.mkdir()
    (g2 / "AlanWake2.exe").write_bytes(b"MZ" + b"\x00" * 4096)

    (cfg / "gog_store" / "installed.json").write_text(
        json.dumps(
            {
                "installed": [
                    {"title": "Hollow Knight", "install_path": str(g1), "is_dlc": False},
                    {"title": "Soundtrack DLC", "install_path": str(g1), "is_dlc": True},
                ]
            }
        ),
        encoding="utf-8",
    )
    (cfg / "legendaryConfig" / "legendary" / "installed.json").write_text(
        json.dumps(
            {
                "AW2": {
                    "title": "Alan Wake 2",
                    "install_path": str(g2),
                    "app_name": "AW2",
                }
            }
        ),
        encoding="utf-8",
    )

    with patch("deckbridge.core.naming.sys.platform", "linux"):
        games = scan_heroic_games([str(cfg)])
    names = {g.clean_name for g in games}
    assert names == {"Hollow Knight", "Alan Wake 2"}


def test_lutris_scanner_reads_sqlite_readonly_and_skips_steam_runner(tmp_path: Path) -> None:
    db_path = tmp_path / "pga.db"
    g1 = tmp_path / "Witcher3"
    g1.mkdir()
    (g1 / "witcher3.exe").write_bytes(b"MZ" + b"\x00" * 4096)

    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE games (id INTEGER PRIMARY KEY, name TEXT, directory TEXT, runner TEXT, installed INTEGER)"
    )
    conn.execute(
        "INSERT INTO games (name, directory, runner, installed) VALUES (?, ?, ?, ?)",
        ("The Witcher 3", str(g1), "wine", 1),
    )
    conn.execute(
        "INSERT INTO games (name, directory, runner, installed) VALUES (?, ?, ?, ?)",
        ("Portal 2", str(g1), "steam", 1),
    )
    conn.commit()
    conn.close()

    games = scan_lutris_games([str(db_path)])
    assert len(games) == 1
    assert games[0].clean_name == "The Witcher 3"
    assert games[0].source == "Lutris"


def test_standalone_scanner_discovers_subfolders_and_ignores_system_dirs(tmp_path: Path) -> None:
    games_root = tmp_path / "Games"
    (games_root / "Spider-Man").mkdir(parents=True)
    (games_root / "Spider-Man" / "SpiderMan.exe").write_bytes(b"MZ" + b"\x00" * 2048)
    (games_root / "_CommonRedist").mkdir(parents=True)
    (games_root / "_CommonRedist" / "vcredist.exe").write_bytes(b"MZ" + b"\x00" * 2048)

    discovered = scan_standalone_games([str(games_root)], include_launchers=False)
    assert len(discovered) == 1
    assert discovered[0].clean_name == "Spider-Man"

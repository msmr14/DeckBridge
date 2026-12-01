"""Lutris installed games scanner (Linux / SteamOS SQLite pga.db, read-only)."""

from __future__ import annotations

import logging
import os
import sqlite3
from pathlib import Path

from deckbridge.core.models import DiscoveredGame
from deckbridge.core.naming import clean_game_name, find_best_game_exe
from deckbridge.core.platform_utils import is_windows, normalize_path_key

logger = logging.getLogger("DeckBridge.Scanners.Lutris")


def _default_lutris_db_paths() -> list[Path]:
    home = Path.home()
    return [
        home / ".local" / "share" / "lutris" / "pga.db",
        home / ".var" / "app" / "net.lutris.Lutris" / "data" / "lutris" / "pga.db",
    ]


def scan_lutris_games(db_paths: list[str] | None = None) -> list[DiscoveredGame]:
    """Reads installed games from Lutris SQLite database in read-only mode."""
    if db_paths is None and is_windows():
        return []

    paths = [Path(p) for p in db_paths] if db_paths else _default_lutris_db_paths()
    games: list[DiscoveredGame] = []
    seen_keys: set[str] = set()

    for db_path in paths:
        if not db_path.is_file():
            continue
        conn: sqlite3.Connection | None = None
        try:
            uri = f"{db_path.resolve().as_uri()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=2.0)
            cursor = conn.execute(
                "SELECT name, directory, runner FROM games "
                "WHERE installed = 1 AND directory IS NOT NULL AND directory != ''"
            )
            rows = cursor.fetchall()
        except Exception as exc:
            logger.debug("Could not query Lutris DB %s: %s", db_path, exc)
            continue
        finally:
            if conn is not None:
                conn.close()

        for name, directory, runner in rows:
            if not directory or not os.path.isdir(directory):
                continue
            # Skip Steam-runner entries so we don't duplicate native Steam games
            if str(runner or "").lower() == "steam":
                continue

            norm_dir = os.path.normpath(str(directory))
            title = str(name or "").strip() or os.path.basename(norm_dir)
            clean = clean_game_name(title)

            best = find_best_game_exe(norm_dir, clean)
            if not best:
                continue

            exe_path = os.path.normpath(best["path"])
            key = normalize_path_key(exe_path)
            if key in seen_keys:
                continue
            seen_keys.add(key)

            games.append(
                DiscoveredGame(
                    name=title,
                    clean_name=clean,
                    exe_path=exe_path,
                    start_dir=norm_dir,
                    folder_name=title,
                    folder_path=norm_dir,
                    source="Lutris",
                )
            )

    return games

"""GOG Galaxy (Windows Registry) and cross-platform goggame-*.info scanner."""

from __future__ import annotations

import glob
import json
import logging
import os
import sys

from deckbridge.core.models import DiscoveredGame
from deckbridge.core.naming import clean_game_name, find_best_game_exe, is_valid_executable
from deckbridge.core.platform_utils import normalize_path_key

logger = logging.getLogger("DeckBridge.Scanners.GOG")


def scan_gog_info_in_dir(root_dir: str) -> list[DiscoveredGame]:
    """
    Cross-platform scanner for GOG `goggame-*.info` metadata files inside a directory.
    Works on Linux / SteamOS as well as Windows.
    """
    if not os.path.isdir(root_dir):
        return []

    games: list[DiscoveredGame] = []
    seen_keys: set[str] = set()

    patterns = [
        os.path.join(root_dir, "goggame-*.info"),
        os.path.join(root_dir, "*", "goggame-*.info"),
    ]
    info_files: list[str] = []
    for pat in patterns:
        info_files.extend(glob.glob(pat))

    for info_path in sorted(set(info_files)):
        try:
            with open(info_path, encoding="utf-8", errors="ignore") as fh:
                data = json.load(fh)
        except Exception as exc:
            logger.debug("Error reading GOG info %s: %s", info_path, exc)
            continue

        if not isinstance(data, dict):
            continue

        game_dir = os.path.dirname(info_path)
        name = str(data.get("name", "")).strip() or os.path.basename(game_dir)
        game_id = str(data.get("gameId", "")).strip()
        clean = clean_game_name(name)

        exe_path: str | None = None
        play_tasks = data.get("playTasks")
        if isinstance(play_tasks, list):
            for task in play_tasks:
                if not isinstance(task, dict):
                    continue
                if task.get("category") != "game" and not task.get("isPrimary"):
                    continue
                rel_path = str(task.get("path", "")).strip()
                if rel_path:
                    cand = os.path.normpath(os.path.join(game_dir, rel_path))
                    if os.path.isfile(cand) and is_valid_executable(
                        os.path.basename(cand), clean_name=clean
                    ):
                        exe_path = cand
                        break

        if not exe_path:
            best = find_best_game_exe(game_dir, clean)
            if best:
                exe_path = os.path.normpath(best["path"])

        if not exe_path or not os.path.isfile(exe_path):
            continue

        key = normalize_path_key(exe_path)
        if key in seen_keys:
            continue
        seen_keys.add(key)

        games.append(
            DiscoveredGame(
                name=name,
                clean_name=clean,
                exe_path=exe_path,
                start_dir=game_dir,
                folder_name=name,
                folder_path=game_dir,
                source="GOG",
                game_id=game_id,
            )
        )

    return games


def scan_gog_games() -> list[DiscoveredGame]:
    """Scans GOG Galaxy installed games from the Windows Registry."""
    if sys.platform != "win32":
        return []
    import winreg

    games: list[DiscoveredGame] = []
    seen_keys: set[str] = set()

    roots = (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER)
    subkeys = (
        r"SOFTWARE\WOW6432Node\GOG.com\Games",
        r"SOFTWARE\GOG.com\Games",
    )

    for root_h in roots:
        for sub_path in subkeys:
            try:
                with winreg.OpenKey(root_h, sub_path) as parent_key:
                    num_subkeys = winreg.QueryInfoKey(parent_key)[0]
                    for idx in range(num_subkeys):
                        gk_name = winreg.EnumKey(parent_key, idx)
                        try:
                            with winreg.OpenKey(parent_key, gk_name) as gk:

                                def _val(key_name: str, handle=gk) -> str:
                                    try:
                                        val, _ = winreg.QueryValueEx(handle, key_name)
                                        return str(val).strip() if val else ""
                                    except OSError:
                                        return ""

                                g_name = _val("gameName") or _val("GAMENAME")
                                g_path = _val("path") or _val("PATH")
                                g_exe = _val("exe") or _val("EXE")
                                g_id = _val("gameID") or _val("GAMEID") or gk_name

                                if not g_path or not os.path.isdir(g_path):
                                    continue

                                norm_dir = os.path.normpath(g_path)
                                target_exe: str | None = None
                                if g_exe:
                                    cand = (
                                        os.path.normpath(g_exe)
                                        if os.path.isabs(g_exe)
                                        else os.path.normpath(os.path.join(norm_dir, g_exe))
                                    )
                                    if os.path.isfile(cand):
                                        target_exe = cand

                                clean = clean_game_name(g_name or os.path.basename(norm_dir))
                                if not target_exe:
                                    best = find_best_game_exe(norm_dir, clean)
                                    if best:
                                        target_exe = os.path.normpath(best["path"])

                                if not target_exe or not os.path.isfile(target_exe):
                                    continue
                                if not is_valid_executable(
                                    os.path.basename(target_exe), clean_name=clean
                                ):
                                    continue

                                key = normalize_path_key(target_exe)
                                if key in seen_keys:
                                    continue
                                seen_keys.add(key)

                                games.append(
                                    DiscoveredGame(
                                        name=g_name or os.path.basename(norm_dir),
                                        clean_name=clean,
                                        exe_path=target_exe,
                                        start_dir=norm_dir,
                                        folder_name=g_name or os.path.basename(norm_dir),
                                        folder_path=norm_dir,
                                        source="GOG Galaxy",
                                        game_id=g_id,
                                    )
                                )
                        except OSError:
                            continue
            except OSError:
                continue

    return games

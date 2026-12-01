"""Standalone directory scanner and unified multi-launcher aggregator."""

from __future__ import annotations

import logging
import os
from collections.abc import Sequence

from deckbridge.core.models import DiscoveredGame
from deckbridge.core.naming import (
    IGNORE_ROOT_NAMES,
    IGNORE_SUBFOLDERS,
    clean_game_name,
    find_best_game_exe,
    parse_folder_list,
)
from deckbridge.core.platform_utils import normalize_path_key
from deckbridge.core.scanners.epic import scan_epic_games
from deckbridge.core.scanners.gog import scan_gog_games, scan_gog_info_in_dir
from deckbridge.core.scanners.heroic import scan_heroic_games
from deckbridge.core.scanners.lutris import scan_lutris_games

logger = logging.getLogger("DeckBridge.Scanners.Standalone")


def scan_standalone_games(
    root_directories: str | Sequence[str],
    include_launchers: bool = False,
) -> list[DiscoveredGame]:
    """
    Scans custom game root directories (e.g. ~/Games, C:\\Games, microSD)
    and optionally merges games discovered from installed launchers
    (Epic, GOG, Heroic, Lutris).
    """
    parsed_roots = parse_folder_list(root_directories)
    discovered: list[DiscoveredGame] = []
    seen_keys: set[str] = set()

    def _append_unique(game: DiscoveredGame) -> None:
        key = normalize_path_key(game.exe_path)
        if key and key not in seen_keys:
            seen_keys.add(key)
            discovered.append(game)

    for root_dir in parsed_roots:
        norm_root = os.path.normpath(root_dir)
        if not os.path.isdir(norm_root):
            logger.debug("Game root directory does not exist: %s", norm_root)
            continue

        # First check for GOG .info metadata in this root (accurate primary executable)
        for gog_game in scan_gog_info_in_dir(norm_root):
            _append_unique(gog_game)

        logger.info("Scanning games folder: %s", norm_root)
        try:
            entries = sorted(os.listdir(norm_root))
        except OSError as exc:
            logger.warning("Failed to list directory %s: %s", norm_root, exc)
            continue

        found_under_root = False
        for item in entries:
            item_path = os.path.join(norm_root, item)
            if not os.path.isdir(item_path):
                continue
            item_low = item.lower()
            if (
                item.startswith(("$", "."))
                or item_low in IGNORE_SUBFOLDERS
                or item_low in IGNORE_ROOT_NAMES
            ):
                continue

            clean = clean_game_name(item)
            best = find_best_game_exe(item_path, clean)
            if not best:
                logger.debug("No suitable executable found in: %s", item)
                continue

            found_under_root = True
            exe_norm = os.path.normpath(best["path"])
            _append_unique(
                DiscoveredGame(
                    name=item,
                    clean_name=clean,
                    exe_path=exe_norm,
                    start_dir=item_path,
                    folder_name=item,
                    folder_path=item_path,
                    exe_name=best["name"],
                    exe_size=best["size"],
                    source="Standalone",
                )
            )

        # If no subfolder games were found, check if root itself is a single game folder
        norm_root_key = normalize_path_key(norm_root)
        root_prefix = (
            norm_root_key if norm_root_key.endswith(os.sep) else norm_root_key + os.sep
        )
        has_any_in_root = found_under_root or any(
            normalize_path_key(g.folder_path) == norm_root_key
            or normalize_path_key(g.folder_path).startswith(root_prefix)
            for g in discovered
        )

        if not has_any_in_root:
            root_name = os.path.basename(norm_root)
            root_low = root_name.lower()
            if (
                root_name
                and not root_name.startswith(("$", "."))
                and root_low not in IGNORE_SUBFOLDERS
                and root_low not in IGNORE_ROOT_NAMES
            ):
                clean = clean_game_name(root_name)
                best = find_best_game_exe(norm_root, clean, max_depth=2)
                if best:
                    exe_norm = os.path.normpath(best["path"])
                    _append_unique(
                        DiscoveredGame(
                            name=root_name,
                            clean_name=clean,
                            exe_path=exe_norm,
                            start_dir=norm_root,
                            folder_name=root_name,
                            folder_path=norm_root,
                            exe_name=best["name"],
                            exe_size=best["size"],
                            source="Standalone",
                        )
                    )

    if include_launchers:
        for scanner_name, scanner_fn in (
            ("Epic", scan_epic_games),
            ("GOG", scan_gog_games),
            ("Heroic", scan_heroic_games),
            ("Lutris", scan_lutris_games),
        ):
            try:
                for game in scanner_fn():
                    _append_unique(game)
            except Exception as exc:
                logger.debug("%s scanner error: %s", scanner_name, exc)

    discovered.sort(key=lambda g: g.clean_name.lower())
    return discovered


def scan_all_games(
    root_directories: str | Sequence[str],
    include_launchers: bool = True,
) -> list[DiscoveredGame]:
    """Convenience wrapper scanning directories plus all supported launchers."""
    return scan_standalone_games(root_directories, include_launchers=include_launchers)

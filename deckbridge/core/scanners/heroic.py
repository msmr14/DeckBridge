"""Heroic Games Launcher scanner (Linux / SteamOS native and Flatpak)."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from deckbridge.core.models import DiscoveredGame
from deckbridge.core.naming import clean_game_name, find_best_game_exe, is_valid_executable
from deckbridge.core.platform_utils import is_windows, normalize_path_key

logger = logging.getLogger("DeckBridge.Scanners.Heroic")


def _default_heroic_config_dirs() -> list[Path]:
    home = Path.home()
    return [
        home / ".config" / "heroic",
        home / ".var" / "app" / "com.heroicgameslauncher.hgl" / "config" / "heroic",
    ]


def _extract_entries(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, dict):
        if "installed" in data and isinstance(data["installed"], list):
            return [e for e in data["installed"] if isinstance(e, dict)]
        if "games" in data and isinstance(data["games"], list):
            return [e for e in data["games"] if isinstance(e, dict)]
        return [v for v in data.values() if isinstance(v, dict)]
    if isinstance(data, list):
        return [e for e in data if isinstance(e, dict)]
    return []


def scan_heroic_games(config_dirs: list[str] | None = None) -> list[DiscoveredGame]:
    """
    Discovers installed Epic/GOG/Sideload games managed by Heroic Games Launcher
    on Linux and SteamOS (both native package and Flatpak).
    """
    if config_dirs is None and is_windows():
        return []

    dirs = [Path(d) for d in config_dirs] if config_dirs else _default_heroic_config_dirs()
    games: list[DiscoveredGame] = []
    seen_keys: set[str] = set()

    rel_manifests = (
        ("Heroic (GOG)", Path("gog_store") / "installed.json"),
        ("Heroic (Epic)", Path("legendaryConfig") / "legendary" / "installed.json"),
        ("Heroic", Path("sideload_apps") / "library.json"),
    )

    for cfg_dir in dirs:
        if not cfg_dir.is_dir():
            continue
        for source_label, rel_path in rel_manifests:
            manifest = cfg_dir / rel_path
            if not manifest.is_file():
                continue
            try:
                with manifest.open("r", encoding="utf-8", errors="ignore") as fh:
                    raw = json.load(fh)
            except Exception as exc:
                logger.debug("Failed to parse Heroic manifest %s: %s", manifest, exc)
                continue

            for entry in _extract_entries(raw):
                if entry.get("is_dlc"):
                    continue

                install_path = str(
                    entry.get("install_path") or entry.get("folder_name") or ""
                ).strip()
                title = str(
                    entry.get("title")
                    or entry.get("app_name")
                    or entry.get("appName")
                    or ""
                ).strip()

                # Sideloaded apps store executable directly
                explicit_exe = ""
                install_obj = entry.get("install")
                if isinstance(install_obj, dict):
                    explicit_exe = str(install_obj.get("executable") or "").strip()
                if not explicit_exe:
                    explicit_exe = str(entry.get("executable") or "").strip()

                if not install_path and explicit_exe:
                    install_path = os.path.dirname(explicit_exe)

                if not install_path or not os.path.isdir(install_path):
                    continue

                norm_dir = os.path.normpath(install_path)
                display_title = title or os.path.basename(norm_dir)
                clean = clean_game_name(display_title)

                exe_path: str | None = None
                if explicit_exe:
                    cand = (
                        os.path.normpath(explicit_exe)
                        if os.path.isabs(explicit_exe)
                        else os.path.normpath(os.path.join(norm_dir, explicit_exe))
                    )
                    if os.path.isfile(cand) and is_valid_executable(
                        os.path.basename(cand), clean_name=clean
                    ):
                        exe_path = cand

                if not exe_path:
                    best = find_best_game_exe(norm_dir, clean)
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
                        name=display_title,
                        clean_name=clean,
                        exe_path=exe_path,
                        start_dir=norm_dir,
                        folder_name=display_title,
                        folder_path=norm_dir,
                        source=source_label,
                        app_id_str=str(entry.get("app_name") or entry.get("appName") or ""),
                    )
                )

    return games

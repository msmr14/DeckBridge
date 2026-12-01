"""Persistent application configuration with atomic writes and clean defaults."""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from deckbridge.core.platform_utils import (
    get_app_data_dir,
    get_base_dir,
    is_frozen,
    is_windows,
)

logger = logging.getLogger("DeckBridge.Config")


def get_available_drives() -> list[str]:
    """Returns active mounted Windows drive roots or Linux/SteamOS media mount points."""
    drives: list[str] = []
    if is_windows():
        import string

        for letter in string.ascii_uppercase:
            root = f"{letter}:\\"
            if os.path.exists(root):
                drives.append(f"{letter}:")
    else:
        drives.append("/")
        for media_base in ("/run/media", "/media"):
            if not os.path.isdir(media_base):
                continue
            try:
                for entry in os.listdir(media_base):
                    entry_path = os.path.join(media_base, entry)
                    if not os.path.isdir(entry_path):
                        continue
                    drives.append(entry_path)
                    try:
                        for sub in os.listdir(entry_path):
                            sub_path = os.path.join(entry_path, sub)
                            if os.path.isdir(sub_path):
                                drives.append(sub_path)
                    except OSError:
                        pass
            except OSError:
                pass
        if os.path.isdir("/run/media/mmcblk0p1") and "/run/media/mmcblk0p1" not in drives:
            drives.append("/run/media/mmcblk0p1")

    return list(dict.fromkeys(drives))


def get_default_game_folders(existing_only: bool = True) -> list[str]:
    """
    Lazily discovers standard game folders across drives, Steam Deck microSD,
    and installed launcher directories. Never called at module import time.
    """
    candidates: list[str] = []
    drives = get_available_drives()

    if not is_windows():
        home = str(Path.home())
        candidates.extend(
            [
                os.path.join(home, "Games"),
                os.path.join(home, "Games", "Heroic"),
                os.path.join(home, "Games", "Lutris"),
                os.path.join(home, "Games", "GOG Games"),
                os.path.join(home, "Games", "Epic Games"),
                os.path.join(home, "Games", "EA Games"),
                os.path.join(home, "Games", "Ubisoft"),
                os.path.join(home, "Games", "Amazon Games"),
                os.path.join(home, "Games", "itch"),
                os.path.join(
                    home,
                    ".var",
                    "app",
                    "com.heroicgameslauncher.hgl",
                    "config",
                    "heroic",
                    "Games",
                ),
                os.path.join(home, ".local", "share", "lutris", "games"),
                os.path.join(home, ".wine", "drive_c", "Games"),
                "/run/media/mmcblk0p1/Games",
                "/run/media/mmcblk0p1/games",
            ]
        )
        for drive in drives:
            if drive != "/":
                candidates.extend(
                    [
                        os.path.join(drive, "Games"),
                        os.path.join(drive, "games"),
                        os.path.join(drive, "Heroic"),
                        os.path.join(drive, "Lutris"),
                    ]
                )
    else:
        for drive in drives:
            candidates.extend(
                [
                    f"{drive}\\Games",
                    f"{drive}\\Игры",
                    f"{drive}\\PC Games",
                    f"{drive}\\Portable Games",
                    f"{drive}\\Standalone Games",
                    f"{drive}\\Epic Games",
                    f"{drive}\\GOG Games",
                    f"{drive}\\GOG Galaxy\\Games",
                    f"{drive}\\EA Games",
                    f"{drive}\\Origin Games",
                    f"{drive}\\Ubisoft Games",
                    f"{drive}\\Ubisoft\\games",
                    f"{drive}\\Amazon Games\\Library",
                    f"{drive}\\itch\\apps",
                    f"{drive}\\Playnite\\Games",
                ]
            )
        candidates.extend(
            [
                os.path.expandvars(r"%ProgramFiles%\Epic Games"),
                os.path.expandvars(r"%ProgramFiles(x86)%\Epic Games"),
                os.path.expandvars(r"%ProgramFiles(x86)%\GOG Galaxy\Games"),
                os.path.expandvars(r"%ProgramFiles%\GOG Galaxy\Games"),
                os.path.expandvars(r"%ProgramFiles%\EA Games"),
                os.path.expandvars(r"%ProgramFiles(x86)%\Origin Games"),
                os.path.expandvars(r"%ProgramFiles(x86)%\Ubisoft\Ubisoft Game Launcher\games"),
                os.path.expandvars(r"%ProgramFiles%\Ubisoft\Ubisoft Game Launcher\games"),
                os.path.expandvars(r"%LOCALAPPDATA%\Amazon Games\Library"),
                os.path.expandvars(r"%APPDATA%\itch\apps"),
                os.path.expandvars(r"%LOCALAPPDATA%\itch\apps"),
                os.path.expandvars(r"%APPDATA%\Playnite\Games"),
                os.path.expandvars(r"%LOCALAPPDATA%\Playnite\Games"),
            ]
        )

    seen: set[str] = set()
    results: list[str] = []
    for raw in candidates:
        if not raw or "%" in raw:
            continue
        norm = os.path.normpath(raw)
        key = os.path.normcase(norm)
        if key in seen:
            continue
        seen.add(key)
        if not existing_only or os.path.isdir(norm):
            results.append(norm)

    if not results and existing_only:
        if not is_windows():
            return [os.path.join(str(Path.home()), "Games")]
        return [r"C:\Games"]

    return results


def get_default_config_path() -> Path:
    """
    Returns config.json path. Supports portable mode if a writable config.json
    exists alongside the executable; otherwise uses the user app data directory.
    """
    candidates: list[Path] = []
    if is_frozen():
        candidates.append(Path(sys.executable).resolve().parent)
    candidates.append(get_base_dir())

    for cand_dir in candidates:
        portable_cfg = cand_dir / "config.json"
        if portable_cfg.is_file() and os.access(cand_dir, os.W_OK):
            return portable_cfg

    return get_app_data_dir() / "config.json"


def default_config() -> dict[str, Any]:
    """Builds a fresh default configuration dictionary."""
    return {
        "game_folders": get_default_game_folders(existing_only=True),
        "steam_path": "",
        "user_id": "",
        "download_artwork": True,
        "backup_shortcuts": True,
        "steamgriddb_key": "",
        "auto_steam_lifecycle": False,
        "auto_scan": True,
        "theme": "Auto",
        "sync_accent_color": True,
        "language": "auto",
        "first_run": True,
    }


def load_app_config(config_path: Path | str | None = None) -> dict[str, Any]:
    """Loads configuration from disk, merging with defaults cleanly."""
    cfg = default_config()
    target = Path(config_path) if config_path is not None else get_default_config_path()

    if target.is_file():
        try:
            with target.open("r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                cfg.update(loaded)
                cfg["first_run"] = False
        except Exception as exc:
            logger.warning("Failed to load config %s: %s", target, exc)

    # Ensure types remain sane even if config.json was hand-edited
    if not isinstance(cfg.get("game_folders"), list):
        cfg["game_folders"] = get_default_game_folders(existing_only=True)
    cfg["steam_path"] = str(cfg.get("steam_path") or "")
    cfg["user_id"] = str(cfg.get("user_id") or "")
    cfg["steamgriddb_key"] = str(cfg.get("steamgriddb_key") or "")
    cfg["language"] = str(cfg.get("language") or "auto")
    return cfg


def save_app_config(
    config_data: dict[str, Any],
    config_path: Path | str | None = None,
) -> Path:
    """Persists configuration atomically (tempfile + fsync + os.replace)."""
    target = Path(config_path) if config_path is not None else get_default_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)

    tmp_path: str | None = None
    try:
        fd, tmp_path = tempfile.mkstemp(
            dir=str(target.parent),
            prefix="config_",
            suffix=".tmp",
        )
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(config_data, fh, indent=2, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
        return target
    except Exception:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise

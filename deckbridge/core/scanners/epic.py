"""Epic Games Launcher manifest (*.item) scanner."""

from __future__ import annotations

import glob
import json
import logging
import os

from deckbridge.core.models import DiscoveredGame
from deckbridge.core.naming import clean_game_name, find_best_game_exe, is_valid_executable
from deckbridge.core.platform_utils import normalize_path_key

logger = logging.getLogger("DeckBridge.Scanners.Epic")

_LAUNCHER_APP_NAMES = frozenset(
    {
        "launcher",
        "epicgameslauncher",
        "eos",
        "epicgames",
        "epicgamesstore",
        "epiconlineservices",
    }
)
_LAUNCHER_PREFIXES = (
    "ue_",
    "unrealengine",
    "launcher",
    "epicgameslauncher",
    "epic_games",
    "eos",
)
_LAUNCHER_DISPLAY_SUBSTRINGS = (
    "epic games launcher",
    "epic games",
    "epic launcher",
    "epic online services",
    "unreal engine",
    "prerequisites",
    "epic games store",
    "eos",
)
_LAUNCHER_BINARIES = (
    "epicgameslauncher",
    "epicgamesupdater",
    "unrealenginelauncher",
    "epiconlineservices",
    "epicwebhelper",
    "eosbootstrapper",
    "eosoverlayrenderer",
)


def _default_epic_manifest_dir() -> str:
    program_data = os.environ.get("ProgramData") or r"C:\ProgramData"
    return os.path.join(program_data, "Epic", "EpicGamesLauncher", "Data", "Manifests")


def _is_launcher_location(norm_loc: str) -> bool:
    parts = [p.lower() for p in norm_loc.replace("\\", "/").split("/") if p]
    for idx in range(len(parts) - 1):
        if parts[idx] in ("epic games", "epicgames") and parts[idx + 1] == "launcher":
            return True
    return False


def scan_epic_games(manifest_dir: str | None = None) -> list[DiscoveredGame]:
    """Parses Epic Games Launcher manifests (*.item) to detect installed games."""
    target_dir = manifest_dir or _default_epic_manifest_dir()
    if not os.path.isdir(target_dir):
        return []

    games: list[DiscoveredGame] = []
    seen_keys: set[str] = set()

    try:
        item_files = sorted(glob.glob(os.path.join(target_dir, "*.item")))
    except OSError as exc:
        logger.debug("Error listing Epic manifests in %s: %s", target_dir, exc)
        return []

    for item_path in item_files:
        try:
            with open(item_path, encoding="utf-8", errors="ignore") as fh:
                data = json.load(fh)
        except Exception as exc:
            logger.debug("Error parsing Epic manifest %s: %s", item_path, exc)
            continue

        if not isinstance(data, dict):
            continue

        display_name = str(data.get("DisplayName", "")).strip()
        install_loc = str(data.get("InstallLocation", "")).strip()
        launch_exe = str(data.get("LaunchExecutable", "")).strip()
        app_name = str(data.get("AppName", "")).strip()

        app_low = app_name.lower()
        disp_low = display_name.lower()
        launch_low = launch_exe.lower()

        if app_low in _LAUNCHER_APP_NAMES or app_low.startswith(_LAUNCHER_PREFIXES):
            continue
        if any(sub in disp_low for sub in _LAUNCHER_DISPLAY_SUBSTRINGS):
            continue
        if any(sub in launch_low for sub in _LAUNCHER_BINARIES):
            continue
        if not display_name or not install_loc:
            continue

        norm_loc = os.path.normpath(install_loc)
        if _is_launcher_location(norm_loc) or not os.path.isdir(norm_loc):
            continue

        clean = clean_game_name(display_name)
        exe_path: str | None = None

        if launch_exe and is_valid_executable(os.path.basename(launch_exe), clean_name=clean):
            cand = os.path.normpath(os.path.join(norm_loc, launch_exe))
            if os.path.isfile(cand):
                exe_path = cand

        if not exe_path:
            best = find_best_game_exe(norm_loc, clean)
            if best:
                exe_path = os.path.normpath(best["path"])

        if not exe_path or not os.path.isfile(exe_path):
            continue

        exe_base = os.path.basename(exe_path).lower()
        if any(sub in exe_base for sub in _LAUNCHER_BINARIES):
            continue
        if not is_valid_executable(os.path.basename(exe_path), clean_name=clean):
            continue

        key = normalize_path_key(exe_path)
        if key in seen_keys:
            continue
        seen_keys.add(key)

        games.append(
            DiscoveredGame(
                name=display_name,
                clean_name=clean,
                exe_path=exe_path,
                start_dir=norm_loc,
                folder_name=display_name,
                folder_path=norm_loc,
                source="Epic Games",
                app_id_str=app_name,
            )
        )

    return games

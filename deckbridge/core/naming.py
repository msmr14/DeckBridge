"""Game title cleaning, folder list parsing, and executable discovery heuristics."""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Sequence
from typing import Any

# Exact executable stems (without extension) representing store launchers themselves.
# Checked by exact match so real games like witcher3.exe, ac_origins.exe, or
# steamworld.exe are never falsely blacklisted by short substring matches.
EXACT_IGNORE_STEMS: frozenset[str] = frozenset(
    {
        "itch",
        "origin",
        "steam",
        "uplay",
        "upc",
        "playnite",
        "galaxyclient",
        "eadesktop",
        "ubisoftconnect",
        "amazongames",
        "setup",
        "install",
        "installer",
        "updater",
        "update",
        "config",
        "benchmark",
    }
)

# Substring keywords indicating non-game helper utilities, redistributables, or crash reporters
IGNORE_KEYWORDS: tuple[str, ...] = (
    "unins",
    "crashhandler",
    "crashreport",
    "crashsender",
    "crashrpt",
    "crash_handler",
    "crash-handler",
    "crashreporter",
    "crashservice",
    "unitycrashhandler",
    "dxsetup",
    "vcredist",
    "vc_redist",
    "dotnet",
    "redist",
    "eac_server",
    "easyanticheat",
    "cleanup",
    "touchup",
    "overlayinjector",
    "bugsplat",
    "bssndrpt",
    "launcher_helper",
    "webhelper",
    "epicwebhelper",
    "cefprocess",
    "crs-handler",
    "crs-video",
    "crs_handler",
    "dedicatedserver",
    "epicgameslauncher",
    "epicgamesupdater",
    "epicinstaller",
    "epiconlineservices",
    "unrealversionselector",
    "unrealeditor",
    "unrealpak",
    "unrealenginelauncher",
    "eosbootstrapper",
    "eosoverlayrenderer",
    "steamservice",
    "steamwebhelper",
    "userhelper",
    "installhelper",
    "uihelper",
    "servicehost",
    "eoshost",
    "originthinsetup",
    "originclient",
    "itch-setup",
)

# Subfolders representing system metadata, redistributables, or launcher internals
IGNORE_SUBFOLDERS: frozenset[str] = frozenset(
    {
        "system volume information",
        "gamesave",
        "$recycle.bin",
        "recovery",
        "launcher",
        "launchers",
        "epic games launcher",
        "directxredist",
        "redist",
        "commonredist",
        "_commonredist",
        "epic online services",
        "crashdumps",
        "support",
        "engine",
        "easyanticheat",
        "battleye",
        "ubisoft game launcher",
        "ea desktop",
        "origin games",
        "epic games",
        "epicgames",
        "__pycache__",
        ".git",
        ".wine",
        "pfx",
        "compatdata",
    }
)

# Extensionless filenames on Unix that are documentation or build metadata, never games
NON_EXECUTABLE_NAMES: frozenset[str] = frozenset(
    {
        "readme",
        "license",
        "licence",
        "copying",
        "authors",
        "credits",
        "changelog",
        "changes",
        "todo",
        "version",
        "build",
        "makefile",
        "dockerfile",
        "gemfile",
        "rakefile",
        "procfile",
        "notice",
        "news",
        "thanks",
        "patents",
        "faq",
        "security",
        "contributing",
        "install",
        "requirements",
        "manifest",
        "history",
        "notes",
        "release_notes",
    }
)

# Root container directory names that must never be mistaken for a single game folder
IGNORE_ROOT_NAMES: frozenset[str] = frozenset(
    {
        "epic games",
        "epicgames",
        "gog games",
        "gog galaxy",
        "games",
        "gamess",
        "игры",
        "pc games",
        "repack games",
        "portable games",
        "standalone games",
        "torrent games",
        "ea games",
        "origin games",
        "electronic arts",
        "ubisoft",
        "ubisoft games",
        "amazon games",
        "playnite",
        "itch",
        "steam",
        "heroic",
        "lutris",
        "program files",
        "program files (x86)",
        "common files",
    }
)

# Known release-group / repack trailing suffixes safe to strip after a hyphen.
# Using an explicit list avoids corrupting genuine titles such as:
# "Spider-Man", "Half-Life", "X-COM", "Pac-Man", "Watch Dogs - Legion".
KNOWN_RELEASE_GROUPS: frozenset[str] = frozenset(
    {
        "rune",
        "codex",
        "empress",
        "flt",
        "plaza",
        "skidrow",
        "razor1911",
        "tenoke",
        "elamigos",
        "fitgirl",
        "dodi",
        "gog",
        "p2p",
        "insaneramzes",
        "portable",
        "repack",
        "goldberg",
        "cpy",
        "hoodlum",
        "darksiders",
        "doge",
        "chronos",
        "kaos",
        "xatab",
        "r.g.mechanics",
        "rgmechanics",
        "mechanics",
        "chovka",
        "canek77",
        "byxatab",
        "tinyiso",
        "reloaded",
        "prophet",
        "steampunks",
        "anadius",
        "i_knoW",
        "iknow",
        "voksi",
        "3dm",
        "ali213",
        "group",
    }
)

_BLACKLIST_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pat)
    for pat in (
        r"^unins\d*\.exe$",
        r"^unitycrashhandler.*\.exe$",
        r"^dxsetup.*\.exe$",
        r"^vcredist.*\.exe$",
        r"^vc_redist.*\.exe$",
        r"^crashreport.*\.exe$",
        r"^epiconlineservices.*\.exe$",
        r"^epicgameslauncher.*\.exe$",
        r"^epicgamesupdater.*\.exe$",
        r"^unrealenginelauncher.*\.exe$",
        r"^eosbootstrapper.*\.exe$",
        r"^eosoverlayrenderer.*\.exe$",
        r"^epicwebhelper.*\.exe$",
    )
)

_LINUX_VALID_EXTENSIONS: tuple[str, ...] = (
    ".exe",
    ".sh",
    ".x86_64",
    ".x86",
    ".bin",
    ".appimage",
)

_RELEASE_GROUP_LOWER = frozenset(g.lower() for g in KNOWN_RELEASE_GROUPS)


def parse_folder_list(inputs: str | Sequence[str]) -> list[str]:
    """
    Parses directory inputs handling semicolons, newlines, commas, or
    space-separated Windows drive paths (e.g. 'C:\\Games D:\\Games').
    """
    items: Sequence[str] = [inputs] if isinstance(inputs, str) else inputs
    results: list[str] = []

    for raw in items:
        if not raw:
            continue
        item = raw.strip().strip('"').strip("'")
        if not item:
            continue

        if os.path.isdir(item):
            results.append(os.path.normpath(item))
            continue

        parts = re.split(r"[;\n\r,]+|\s+(?=[A-Za-z]:[\\/])", item)
        for part in parts:
            cleaned = part.strip().strip('"').strip("'")
            if cleaned:
                results.append(os.path.normpath(cleaned))

    seen: set[str] = set()
    deduped: list[str] = []
    for path in results:
        key = os.path.normcase(path)
        if key not in seen:
            seen.add(key)
            deduped.append(path)
    return deduped


def clean_game_name(folder_name: str) -> str:
    """
    Cleans release distribution tags and version noise from folder/game names
    while preserving authentic hyphenated titles (e.g. Spider-Man, Half-Life,
    Watch Dogs - Legion).
    """
    if not folder_name or not folder_name.strip():
        return "Unknown Game"

    name = folder_name.strip()

    # 1. Strip trailing release group ONLY if it matches a known group/repack tag
    match = re.search(r"(?:^|\s|.)-(?:\s*)([a-zA-Z0-9_\.]+)$", name)
    if match:
        candidate_tag = match.group(1).strip().lower()
        if candidate_tag in _RELEASE_GROUP_LOWER:
            name = re.sub(r"\s*-\s*[a-zA-Z0-9_\.]+$", "", name)

    # 2. Remove bracketed metadata tags [GOG], [DRM-Free], (2025), (Portable)
    name = re.sub(r"\[.*?\]|\(.*?\)", " ", name)

    # 3. Remove version and build tokens before replacing dots
    name = re.sub(
        r"\b(?:v|ver|version)\s*\.?\s*\d+(?:\.\d+)*\b",
        "",
        name,
        flags=re.IGNORECASE,
    )
    name = re.sub(
        r"\b(build[\s\.\-_]*\d+|patch[\s\.\-_]*\d+|package|archive|portable|repack|multi\d+|x64|x86|rus|eng)\b",
        "",
        name,
        flags=re.IGNORECASE,
    )

    # 4. Replace dots and underscores with spaces (keep genuine hyphens intact)
    name = name.replace(".", " ").replace("_", " ")

    # 5. Trim dangling separators left behind after tag removal
    name = re.sub(r"\s+", " ", name).strip(" -")

    if not name:
        name = folder_name.strip()
    return name or "Unknown Game"


def is_valid_executable(filename: str, clean_name: str = "") -> bool:
    """Checks whether a filename looks like a legitimate game executable."""
    if not filename or not isinstance(filename, str):
        return False

    lower = filename.lower()
    if lower.startswith("."):
        return False

    if sys.platform == "win32":
        if not lower.endswith(".exe"):
            return False
    else:
        if not lower.endswith(_LINUX_VALID_EXTENSIONS):
            if "." in lower:
                return False
            if lower in NON_EXECUTABLE_NAMES:
                return False

    clean_lower = clean_name.lower() if clean_name else ""
    stem_lower = os.path.splitext(lower)[0]

    if stem_lower in EXACT_IGNORE_STEMS:
        return False

    for pat in _BLACKLIST_PATTERNS:
        if pat.match(lower):
            return False

    for kw in IGNORE_KEYWORDS:
        if kw in lower:
            if (
                clean_lower
                and kw in clean_lower
                and kw in ("crash", "patch", "tool", "config", "server")
            ):
                continue
            return False

    return True


def is_native_linux_executable(file_path: str) -> bool:
    """Returns True if file_path is a native ELF binary, shell script, or AppImage."""
    lower = os.path.basename(file_path).lower()
    if lower.endswith(".exe"):
        return False
    if lower.endswith((".sh", ".x86_64", ".x86", ".bin", ".appimage")):
        return True
    try:
        with open(file_path, "rb") as probe:
            header = probe.read(4)
            return header.startswith(b"\x7fELF") or header.startswith(b"#!")
    except OSError:
        return False


def find_best_game_exe(
    game_folder_path: str,
    clean_name: str,
    max_depth: int = 3,
) -> dict[str, Any] | None:
    """
    Walks a game directory up to `max_depth` to locate the primary game executable.
    Prioritizes root/shallow executables matching the game name, then largest binary.
    """
    norm_folder = os.path.normpath(game_folder_path)
    if not os.path.isdir(norm_folder):
        return None

    candidates: list[dict[str, Any]] = []
    base_depth = len(norm_folder.rstrip(os.sep).split(os.sep))

    for root, dirs, files in os.walk(norm_folder, followlinks=False):
        current_depth = len(root.rstrip(os.sep).split(os.sep)) - base_depth
        if current_depth > max_depth:
            dirs.clear()
            continue

        # Prune ignored subfolders early to avoid unnecessary traversal
        dirs[:] = [
            d
            for d in dirs
            if not d.startswith(".") and d.lower() not in IGNORE_SUBFOLDERS
        ]

        for filename in files:
            if not is_valid_executable(filename, clean_name=clean_name):
                continue

            full_path = os.path.join(root, filename)

            # On Unix, extensionless candidates must be genuine ELF/shebang or +x
            if sys.platform != "win32" and "." not in filename:
                if not is_native_linux_executable(full_path) and not os.access(
                    full_path, os.X_OK
                ):
                    continue

            try:
                size = os.path.getsize(full_path)
            except OSError:
                continue

            candidates.append(
                {
                    "name": filename,
                    "path": full_path,
                    "size": size,
                    "depth": current_depth,
                }
            )

    if not candidates:
        return None

    def _normalize_stem(text: str) -> str:
        text = re.sub(
            r"[-_]?(win64|win32|x64|x86)[-_]?(shipping|mastermaster|steampgo)?",
            "",
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(r"[-_]?(shipping|launcher|game)", "", text, flags=re.IGNORECASE)
        return re.sub(r"[^\w]", "", text).lower()

    norm_clean = _normalize_stem(clean_name)

    # 1. Exact stem match (shallowest depth, then largest size)
    raw_exact = [
        c
        for c in candidates
        if norm_clean
        and re.sub(r"[^\w]", "", os.path.splitext(c["name"])[0]).lower() == norm_clean
    ]
    if raw_exact:
        raw_exact.sort(key=lambda c: (c["depth"], -c["size"]))
        return raw_exact[0]

    # 2. Normalized stem match (ignoring -Win64-Shipping etc.)
    norm_matches = [
        c
        for c in candidates
        if norm_clean and _normalize_stem(os.path.splitext(c["name"])[0]) == norm_clean
    ]
    if norm_matches:
        norm_matches.sort(key=lambda c: (c["depth"], -c["size"]))
        return norm_matches[0]

    # 3. Partial match (minimum 4 chars to avoid 'go.exe', 'it.exe' false positives)
    if norm_clean and len(norm_clean) >= 4:
        partial = [
            c
            for c in candidates
            if len(stem := _normalize_stem(os.path.splitext(c["name"])[0])) >= 4
            and (stem in norm_clean or norm_clean in stem)
        ]
        if partial:
            partial.sort(key=lambda c: (-c["size"], c["depth"]))
            return partial[0]

    # 4. Fallback: largest executable binary
    candidates.sort(key=lambda c: (-c["size"], c["depth"]))
    return candidates[0]

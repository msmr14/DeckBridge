"""Safe binary shortcuts.vdf parser, writer, backup rotator, and ID calculator."""

from __future__ import annotations

import ctypes
import logging
import os
import re
import shutil
import stat
import tempfile
import time
import zlib
from typing import Any

import vdf

from deckbridge.core.models import DiscoveredGame
from deckbridge.core.naming import clean_game_name
from deckbridge.core.platform_utils import sanitize_path_string

logger = logging.getLogger("DeckBridge.VDF")

_GRID_FILENAME_RE = re.compile(r"^-?\d+(_hero|_logo|_icon|-icon|p)?\.png$", re.IGNORECASE)


def is_safe_steam_user_id(user_id: Any) -> bool:
    """Validates that steam_user_id is strictly a positive numeric Steam32 ID."""
    if user_id is None:
        return False
    return bool(re.fullmatch(r"\d+", str(user_id).strip()))


def is_safe_grid_path(target_path: str, grid_dir: str) -> bool:
    """
    Ensures target_path sits directly inside grid_dir (no path traversal)
    and matches Steam's expected grid filename schema.
    """
    if not target_path or not grid_dir:
        return False
    try:
        abs_target = os.path.normpath(os.path.abspath(target_path))
        abs_grid = os.path.normpath(os.path.abspath(grid_dir))
        if os.path.normcase(os.path.dirname(abs_target)) != os.path.normcase(abs_grid):
            return False
        base = os.path.basename(abs_target)
        return bool(_GRID_FILENAME_RE.fullmatch(base))
    except Exception:
        return False


def calculate_steam_ids(exe_path: str, app_name: str) -> tuple[int, int, int]:
    """
    Computes Steam non-Steam shortcut identifiers consistently from normalized inputs:
    - grid_id: unsigned 32-bit CRC32 | 0x80000000 (used for grid/{grid_id}p.png)
    - vdf_appid: signed 32-bit int (stored in shortcuts.vdf 'appid')
    - grid_id_64: 64-bit Steam shortcut ID ((grid_id << 32) | 0x02000000)
    """
    norm_exe = sanitize_path_string(exe_path)
    clean_name = app_name.replace("\0", "").strip()
    target = f'"{norm_exe}"{clean_name}'.encode("utf-8", errors="replace")
    crc = zlib.crc32(target) & 0xFFFFFFFF
    grid_id = (crc | 0x80000000) & 0xFFFFFFFF
    vdf_appid = int(ctypes.c_int32(grid_id).value)
    grid_id_64 = (grid_id << 32) | 0x02000000
    return grid_id, vdf_appid, grid_id_64


def get_file_crc32(filepath: str) -> int | None:
    """Calculates CRC32 checksum of a file."""
    try:
        crc = 0
        with open(filepath, "rb") as fh:
            while chunk := fh.read(65536):
                crc = zlib.crc32(chunk, crc)
        return crc & 0xFFFFFFFF
    except OSError:
        return None


def _ensure_writable(path: str) -> None:
    if os.path.exists(path):
        try:
            mode = os.stat(path).st_mode
            if not (mode & stat.S_IWRITE):
                os.chmod(path, mode | stat.S_IWRITE)
        except OSError:
            pass


def backup_shortcuts_file(shortcuts_path: str) -> str | None:
    """
    Creates a 3-generation rotating backup of shortcuts.vdf:
    .bak -> .bak.1 -> .bak.2 -> .bak.3.
    Skips 0-byte files so valid backups are never rotated out, and verifies CRC32.
    """
    if not os.path.isfile(shortcuts_path):
        return None

    try:
        if os.path.getsize(shortcuts_path) == 0:
            logger.warning(
                "Skipping backup of 0-byte shortcuts.vdf (%s) to preserve existing backups.",
                shortcuts_path,
            )
            return None
    except OSError:
        return None

    bak_base = f"{shortcuts_path}.bak"

    try:
        for src_suffix, dst_suffix in ((".2", ".3"), (".1", ".2"), ("", ".1")):
            src = f"{bak_base}{src_suffix}"
            dst = f"{bak_base}{dst_suffix}"
            if os.path.isfile(src):
                _ensure_writable(dst)
                shutil.copy2(src, dst)
    except OSError as exc:
        logger.debug("Backup rotation warning: %s", exc)

    try:
        _ensure_writable(bak_base)
        shutil.copy2(shortcuts_path, bak_base)
        src_crc = get_file_crc32(shortcuts_path)
        dst_crc = get_file_crc32(bak_base)
        if src_crc is not None and dst_crc is not None and src_crc != dst_crc:
            raise OSError(f"Backup CRC32 mismatch ({src_crc:#x} != {dst_crc:#x})")
        logger.debug("Verified backup %s (CRC32: %#x)", bak_base, src_crc or 0)
        return bak_base
    except OSError as exc:
        logger.warning("Failed to create shortcuts.vdf.bak: %s", exc)
        return None


def sanitize_vdf_strings(obj: Any) -> Any:
    """Recursively strips null bytes from string keys and values."""
    if isinstance(obj, str):
        return obj.replace("\0", "")
    if isinstance(obj, dict):
        return {str(k).replace("\0", ""): sanitize_vdf_strings(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [sanitize_vdf_strings(v) for v in obj]
    return obj


def load_shortcuts_vdf(shortcuts_path: str) -> dict[str, Any]:
    """Reads binary shortcuts.vdf or returns an empty {'shortcuts': {}} structure."""
    if os.path.isfile(shortcuts_path):
        try:
            with open(shortcuts_path, "rb") as fh:
                raw = fh.read()
            if raw and raw.strip():
                parsed = vdf.binary_loads(raw)
                if isinstance(parsed, dict):
                    if "shortcuts" in parsed and isinstance(parsed["shortcuts"], dict):
                        return parsed
                    return {"shortcuts": parsed}
        except Exception as exc:
            logger.warning(
                "Failed to parse existing shortcuts.vdf (%s). Starting with empty structure.",
                exc,
            )
    return {"shortcuts": {}}


def save_shortcuts_vdf(shortcuts_path: str, data: dict[str, Any]) -> bool:
    """
    Atomically writes binary shortcuts.vdf:
    1. Sanitizes null bytes and serializes via vdf.binary_dumps().
    2. Reverse-validates binary payload in memory.
    3. Writes to same-directory temporary file with flush + fsync.
    4. Verifies on-disk CRC32 and deserialization.
    5. Atomically swaps via os.replace() with short retry on Windows lock contention.
    """
    parent_dir = os.path.dirname(os.path.abspath(shortcuts_path))
    os.makedirs(parent_dir, exist_ok=True)

    sanitized = sanitize_vdf_strings(data)
    binary_data: bytes = vdf.binary_dumps(sanitized)

    try:
        verify_mem = vdf.binary_loads(binary_data)
        if not isinstance(verify_mem, dict) or "shortcuts" not in verify_mem:
            raise ValueError("Serialized binary missing 'shortcuts' root key")
    except Exception as exc:
        raise RuntimeError(f"In-memory VDF binary validation failed: {exc}") from exc

    mem_crc = zlib.crc32(binary_data) & 0xFFFFFFFF

    fd, tmp_path = tempfile.mkstemp(dir=parent_dir, prefix="shortcuts_", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(binary_data)
            fh.flush()
            os.fsync(fh.fileno())

        with open(tmp_path, "rb") as fh:
            disk_content = fh.read()
        disk_crc = zlib.crc32(disk_content) & 0xFFFFFFFF
        if disk_crc != mem_crc:
            raise ValueError(f"On-disk CRC32 mismatch ({disk_crc:#x} != {mem_crc:#x})")

        verify_disk = vdf.binary_loads(disk_content)
        if not isinstance(verify_disk, dict) or "shortcuts" not in verify_disk:
            raise ValueError("On-disk binary missing 'shortcuts' root key")

        _ensure_writable(shortcuts_path)

        for attempt in range(4):
            try:
                os.replace(tmp_path, shortcuts_path)
                break
            except PermissionError:
                if attempt < 3:
                    time.sleep(0.1)
                    continue
                raise

        logger.info(
            "Atomically wrote %d bytes to %s (CRC32: %#x)",
            len(binary_data),
            shortcuts_path,
            mem_crc,
        )
        return True
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise


def build_shortcut_entry(
    game: DiscoveredGame,
    icon_path: str = "",
) -> dict[str, Any]:
    """Builds a standards-compliant Valve shortcuts.vdf dictionary entry."""
    norm_exe = sanitize_path_string(game.exe_path)
    app_name = (game.clean_name or clean_game_name(game.name)).replace("\0", "").strip()
    start_dir = sanitize_path_string(game.start_dir or os.path.dirname(norm_exe))

    grid_id, vdf_appid, grid_id_64 = calculate_steam_ids(norm_exe, app_name)
    game.grid_id = grid_id
    game.vdf_appid = vdf_appid
    game.grid_id_64 = grid_id_64

    tags_dict: dict[str, str] = {}
    tag_values = list(game.tags)
    if game.source and game.source not in tag_values:
        tag_values.insert(0, game.source)
    for idx, tag in enumerate(tag_values):
        cleaned_tag = str(tag).replace("\0", "").strip()
        if cleaned_tag:
            tags_dict[str(idx)] = cleaned_tag

    return {
        "appid": vdf_appid,
        "AppName": app_name,
        "Exe": f'"{norm_exe}"',
        "StartDir": f'"{start_dir}"',
        "icon": sanitize_path_string(icon_path) if icon_path else "",
        "ShortcutPath": "",
        "LaunchOptions": str(game.launch_options or "").replace("\0", ""),
        "IsHidden": 0,
        "AllowDesktopConfig": 1,
        "AllowOverlay": 1,
        "OpenVR": 0,
        "Devkit": 0,
        "DevkitGameID": "",
        "DevkitOverrideAppId": 0,
        "LastPlayTime": 0,
        "FlatpakAppID": "",
        "tags": tags_dict,
    }


def verify_shortcuts_integrity(
    shortcuts_path: str,
    grid_dir: str | None = None,
) -> tuple[bool, str]:
    """Validates binary shortcuts.vdf deserialization and checks for 0-byte grid images."""
    if not os.path.isfile(shortcuts_path):
        return False, f"shortcuts.vdf does not exist at {shortcuts_path}"

    try:
        with open(shortcuts_path, "rb") as fh:
            content = fh.read()
        parsed = vdf.binary_loads(content)
        if not isinstance(parsed, dict) or "shortcuts" not in parsed:
            return False, "Parsed data does not contain 'shortcuts' root key"
    except Exception as exc:
        return False, f"Failed to deserialize shortcuts.vdf: {exc}"

    if grid_dir and os.path.isdir(grid_dir):
        zero_files: list[str] = []
        for root, _, files in os.walk(grid_dir):
            for fname in files:
                fpath = os.path.join(root, fname)
                try:
                    if os.path.getsize(fpath) == 0:
                        zero_files.append(fname)
                except OSError:
                    pass
        if zero_files:
            return False, f"Found 0-byte images in grid folder: {zero_files}"

    return True, "All verification checks passed successfully."

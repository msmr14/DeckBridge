"""Unified 2-phase synchronization engine (staging + fresh merge + atomic commit)."""

from __future__ import annotations

import logging
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from deckbridge.core.artwork import download_artwork_for_game, search_steam_store_appid
from deckbridge.core.models import DiscoveredGame, SyncOptions, SyncReport
from deckbridge.core.naming import is_native_linux_executable
from deckbridge.core.platform_utils import normalize_path_key, sanitize_path_string
from deckbridge.core.scanners.standalone import scan_standalone_games
from deckbridge.core.steam_lifecycle import (
    get_active_steam_user,
    get_steam_path,
    is_big_picture_mode_running,
    is_gamescope_session,
    is_steam_fully_closed,
    is_steam_running,
    launch_steam,
    safe_close_steam,
)
from deckbridge.core.vdf_store import (
    backup_shortcuts_file,
    build_shortcut_entry,
    calculate_steam_ids,
    is_safe_grid_path,
    is_safe_steam_user_id,
    load_shortcuts_vdf,
    save_shortcuts_vdf,
    verify_shortcuts_integrity,
)

logger = logging.getLogger("DeckBridge.SyncEngine")

ProgressCallback = Callable[[int, int, str], None]
LogCallback = Callable[[str], None]


def _read_existing_exes(shortcuts_data: dict[str, Any]) -> set[str]:
    existing: set[str] = set()
    shortcuts = shortcuts_data.get("shortcuts", {})
    if not isinstance(shortcuts, dict):
        return existing
    for item in shortcuts.values():
        if isinstance(item, dict):
            exe_val = item.get("Exe", "")
            if isinstance(exe_val, str) and exe_val.strip():
                existing.add(normalize_path_key(exe_val))
    return existing


def _maybe_make_native_executable(exe_path: str) -> None:
    """Sets +x on Linux ONLY for genuine native binaries/scripts, never for .exe files."""
    if sys.platform == "win32" or not os.path.isfile(exe_path):
        return
    if not is_native_linux_executable(exe_path):
        return
    try:
        st = os.stat(exe_path)
        if not (st.st_mode & stat.S_IXUSR):
            os.chmod(exe_path, st.st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    except OSError:
        pass


def _copy_staged_artwork(staged_dir: str, real_grid_dir: str) -> int:
    """Safely copies validated staged artwork files into Steam's real grid directory."""
    if not os.path.isdir(staged_dir):
        return 0
    os.makedirs(real_grid_dir, exist_ok=True)
    copied = 0
    for fname in os.listdir(staged_dir):
        src = os.path.join(staged_dir, fname)
        dst = os.path.join(real_grid_dir, fname)
        if not is_safe_grid_path(dst, real_grid_dir):
            logger.warning("Blocked unsafe staged artwork filename: %s", fname)
            continue
        if not os.path.isfile(src) or os.path.getsize(src) == 0:
            continue
        if os.path.exists(dst):
            try:
                mode = os.stat(dst).st_mode
                if not (mode & stat.S_IWRITE):
                    os.chmod(dst, mode | stat.S_IWRITE)
            except OSError:
                pass
        try:
            shutil.copy2(src, dst)
            copied += 1
        except OSError as exc:
            logger.warning("Failed to copy artwork %s: %s", fname, exc)
    return copied


def run_synchronization(
    options: SyncOptions,
    progress_cb: ProgressCallback | None = None,
    log_cb: LogCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> SyncReport:
    """
    Executes the unified, atomic 2-phase synchronization pipeline:
    1. Locate Steam & User ID; validate safety guards.
    2. Stage 1 (while Steam may remain open): discover/filter games and download
       artwork concurrently into an isolated temporary staging directory.
    3. Stage 2 (if Steam running and auto_steam_lifecycle=True): gracefully close Steam
       (refusing to kill Steam inside a SteamOS Gamescope Gaming Mode session).
    4. Stage 3 (while Steam is closed): re-read the freshest shortcuts.vdf from disk,
       merge new entries with icons/tags/launch options, take a single backup (if enabled),
       copy staged artwork, atomically write shortcuts.vdf, and verify integrity.
    5. Stage 4: relaunch Steam (preserving Big Picture mode) if auto-closed.
    """
    report = SyncReport()

    def _log(msg: str) -> None:
        logger.info(msg)
        if log_cb:
            log_cb(msg)

    def _progress(pct: int, text: str) -> None:
        if progress_cb:
            progress_cb(pct, 100, text)

    def _cancelled() -> bool:
        return bool(cancel_event and cancel_event.is_set())

    _progress(5, "Checking Steam status and environment...")
    steam_was_running = is_steam_running()

    if steam_was_running and not options.dry_run:
        if not options.auto_steam_lifecycle:
            report.steam_running = True
            report.message = (
                "Steam is currently running. Close Steam before syncing to protect shortcuts.vdf."
            )
            _log(f"[ERROR] {report.message}")
            return report
        if is_gamescope_session():
            report.steam_running = True
            report.gamescope_blocked = True
            report.message = (
                "Detected SteamOS Gaming Mode (Gamescope). Switch to Desktop Mode "
                "or close Steam manually before syncing."
            )
            _log(f"[WARN] {report.message}")
            return report

    # Locate Steam directory & active user
    _progress(12, "Locating Steam directory...")
    steam_dir = options.steam_path or get_steam_path()
    if not steam_dir or not os.path.isdir(steam_dir):
        report.message = f"Could not locate Steam directory at '{steam_dir}'."
        _log(f"[ERROR] {report.message}")
        return report
    report.steam_path = steam_dir

    user_id = options.steam_user_id or get_active_steam_user(steam_dir)
    if not user_id or not is_safe_steam_user_id(user_id):
        report.message = f"No valid Steam user profile found in '{steam_dir}'."
        _log(f"[ERROR] {report.message}")
        return report
    report.user_id = str(user_id)

    shortcuts_path = os.path.join(steam_dir, "userdata", str(user_id), "config", "shortcuts.vdf")
    grid_dir = os.path.join(steam_dir, "userdata", str(user_id), "config", "grid")
    report.shortcuts_path = shortcuts_path

    _log(f"[INFO] Steam: {steam_dir} | User ID: {user_id}")

    if _cancelled():
        report.cancelled = True
        report.message = "Synchronization cancelled."
        return report

    # Discover games or use explicitly selected snapshot
    _progress(20, "Discovering games...")
    if options.selected_games is not None:
        games = [g for g in options.selected_games if g.selected]
    else:
        games = scan_standalone_games(
            options.game_folders,
            include_launchers=options.include_launchers,
        )
    report.games_found = list(games)

    if not games:
        report.success = True
        report.message = "No games selected or discovered for synchronization."
        _log(f"[INFO] {report.message}")
        _progress(100, "Done")
        return report

    if options.dry_run:
        report.success = True
        report.message = f"Dry run completed. Discovered {len(games)} game(s)."
        _progress(100, "Dry run completed")
        return report

    # Pre-compute normalized Steam IDs and determine which games need artwork
    pre_vdf = load_shortcuts_vdf(shortcuts_path)
    pre_existing = _read_existing_exes(pre_vdf)

    for game in games:
        norm_exe = sanitize_path_string(game.exe_path)
        grid_id, vdf_appid, grid_id_64 = calculate_steam_ids(norm_exe, game.clean_name)
        game.grid_id = grid_id
        game.vdf_appid = vdf_appid
        game.grid_id_64 = grid_id_64

    was_big_picture = is_big_picture_mode_running() if steam_was_running else False
    temp_dir = tempfile.mkdtemp(prefix="deckbridge_stage_")
    staged_grid_dir = os.path.join(temp_dir, "grid")
    os.makedirs(staged_grid_dir, exist_ok=True)

    try:
        # Phase 1: Parallel artwork staging (while Steam may still be alive)
        staged_art_count = 0
        if options.download_artwork:
            art_jobs: list[DiscoveredGame] = []
            for game in games:
                already_exists = normalize_path_key(game.exe_path) in pre_existing
                real_poster = os.path.join(grid_dir, f"{game.grid_id}p.png")
                has_valid_poster = os.path.isfile(real_poster) and os.path.getsize(real_poster) > 0
                if game.custom_cover_path or not already_exists or not has_valid_poster:
                    art_jobs.append(game)

            total_jobs = len(art_jobs)
            if total_jobs > 0:
                _log(f"[STAGE 1] Staging artwork for {total_jobs} game(s)...")
                workers = max(1, min(options.max_artwork_workers, total_jobs))

                def _fetch_one(g: DiscoveredGame) -> tuple[str, int]:
                    if _cancelled():
                        return g.clean_name, 0
                    steam_appid = search_steam_store_appid(g.clean_name, cancel_event=cancel_event)
                    g.steam_appid = steam_appid
                    count = download_artwork_for_game(
                        steam_appid=steam_appid,
                        grid_id=int(g.grid_id or 0),
                        grid_dir=staged_grid_dir,
                        game_folder=g.folder_path,
                        grid_id_64=g.grid_id_64,
                        steamgriddb_key=options.steamgriddb_key,
                        clean_name=g.clean_name,
                        custom_poster_path=g.custom_cover_path,
                        cancel_event=cancel_event,
                    )
                    return g.clean_name, count

                completed = 0
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futures = [pool.submit(_fetch_one, g) for g in art_jobs]
                    for fut in as_completed(futures):
                        if _cancelled():
                            report.cancelled = True
                            report.message = "Synchronization cancelled."
                            return report
                        g_name, cnt = fut.result()
                        staged_art_count += cnt
                        completed += 1
                        pct = 25 + int((completed / total_jobs) * 50)
                        _progress(pct, f"Artwork [{completed}/{total_jobs}]: {g_name}")
                        _log(f"   • {g_name}: {cnt} artwork file(s) staged")

        if _cancelled():
            report.cancelled = True
            report.message = "Synchronization cancelled."
            return report

        # Phase 2: Graceful shutdown if Steam is running
        if is_steam_running():
            if not options.auto_steam_lifecycle:
                report.steam_running = True
                report.message = "Steam was launched during staging. Commit aborted safely."
                _log(f"[ERROR] {report.message}")
                return report

            _progress(80, "Closing Steam safely...")
            _log("[STAGE 2] Requesting graceful Steam shutdown...")
            if not safe_close_steam(steam_path=steam_dir, timeout_sec=12.0):
                report.steam_running = True
                report.message = "Failed to close Steam safely. Synchronization aborted."
                _log(f"[ERROR] {report.message}")
                return report
            steam_was_running = True

        # Phase 3: Fresh merge & fast atomic commit while Steam is strictly closed
        if not is_steam_fully_closed():
            report.steam_running = True
            report.message = "Steam is still active before commit. Aborted for safety."
            return report

        t_commit = time.monotonic()
        _progress(88, "Committing shortcuts.vdf and artwork atomically...")

        # Copy staged artwork to real grid dir first so icons exist on disk
        _copy_staged_artwork(staged_grid_dir, grid_dir)

        # Re-read the freshest shortcuts.vdf AFTER Steam closed (never lose Steam's own edits)
        fresh_vdf = load_shortcuts_vdf(shortcuts_path)
        shortcuts_dict = fresh_vdf.setdefault("shortcuts", {})
        if not isinstance(shortcuts_dict, dict):
            shortcuts_dict = {}
            fresh_vdf["shortcuts"] = shortcuts_dict

        existing_exes = _read_existing_exes(fresh_vdf)
        existing_indices = [int(k) for k in shortcuts_dict if str(k).isdigit()]
        next_idx = max(existing_indices) + 1 if existing_indices else 0

        added_count = 0
        for game in games:
            norm_exe = sanitize_path_string(game.exe_path)
            exe_key = normalize_path_key(norm_exe)
            if exe_key in existing_exes:
                continue

            _maybe_make_native_executable(norm_exe)

            icon_candidate = os.path.join(grid_dir, f"{game.grid_id}_icon.png")
            icon_val = (
                icon_candidate
                if (os.path.isfile(icon_candidate) and os.path.getsize(icon_candidate) > 0)
                else ""
            )

            entry = build_shortcut_entry(game, icon_path=icon_val)
            shortcuts_dict[str(next_idx)] = entry
            existing_exes.add(exe_key)
            next_idx += 1
            added_count += 1
            _log(f"   + Added '{game.clean_name}' (GridID: {game.grid_id})")

        # Single backup rotation (respects user toggle)
        if options.backup_shortcuts and os.path.isfile(shortcuts_path):
            bak = backup_shortcuts_file(shortcuts_path)
            if bak:
                _log(f"   + Backup verified: {bak}")

        # Atomic VDF write
        save_shortcuts_vdf(shortcuts_path, fresh_vdf)

        # Self-verification
        _progress(95, "Verifying shortcuts.vdf integrity...")
        ok, verify_msg = verify_shortcuts_integrity(shortcuts_path, grid_dir)
        report.verification = verify_msg
        if not ok:
            report.success = False
            report.message = f"Integrity verification failed: {verify_msg}"
            _log(f"[ERROR] {report.message}")
            return report

        commit_ms = (time.monotonic() - t_commit) * 1000.0
        _log(f"[STAGE 3] Atomic commit verified in {commit_ms:.1f} ms")

        report.games_added = added_count
        report.art_downloaded = staged_art_count
        report.success = True

        # Phase 4: Resurrect Steam if we closed it
        if steam_was_running and options.auto_steam_lifecycle and options.restart_steam:
            _log(f"[STAGE 4] Relaunching Steam (big_picture={was_big_picture})...")
            report.was_restarted = launch_steam(steam_path=steam_dir, big_picture=was_big_picture)

        report.message = (
            f"Sync completed: added {added_count} game(s), staged {staged_art_count} artwork file(s)."
        )
        _progress(100, "Completed")
        return report
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

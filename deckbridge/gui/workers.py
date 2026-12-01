"""Cooperatively cancellable QThread workers (zero QThread.terminate() usage)."""

from __future__ import annotations

import logging
import os
import threading
import time

from PyQt6.QtCore import QThread, pyqtSignal

from deckbridge.core.artwork import (
    convert_and_save_image,
    fetch_cover_variants,
    is_safe_artwork_url,
    safe_requests_get,
)
from deckbridge.core.models import CoverVariant, DiscoveredGame, SyncOptions, SyncReport
from deckbridge.core.platform_utils import get_covers_cache_dir, normalize_path_key
from deckbridge.core.scanners.standalone import scan_standalone_games
from deckbridge.core.steam_lifecycle import is_steam_running, safe_close_steam
from deckbridge.core.sync_engine import run_synchronization
from deckbridge.core.vdf_store import calculate_steam_ids, load_shortcuts_vdf

logger = logging.getLogger("DeckBridge.GUI.Workers")


class CancellableWorker(QThread):
    """Base QThread supporting cooperative cancellation via threading.Event."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()
        self.requestInterruption()

    def is_cancelled(self) -> bool:
        return self.cancel_event.is_set() or self.isInterruptionRequested()


class StatusPollWorker(CancellableWorker):
    """Polls Steam running status and game directory mtimes off the UI thread."""

    status_ready = pyqtSignal(bool, dict)  # type: ignore[call-arg]

    def __init__(self, game_folders: list[str], parent=None) -> None:
        super().__init__(parent)
        self.game_folders = list(game_folders)

    def run(self) -> None:
        if self.is_cancelled():
            return
        running = is_steam_running()
        mtimes: dict[str, float] = {}
        for folder in self.game_folders:
            if self.is_cancelled():
                return
            try:
                if os.path.isdir(folder):
                    mtimes[folder] = os.path.getmtime(folder)
            except OSError:
                pass
        if not self.is_cancelled():
            self.status_ready.emit(running, mtimes)


class CloseSteamWorker(CancellableWorker):
    """Gracefully closes Steam in a background thread."""

    closed = pyqtSignal(bool)  # type: ignore[call-arg]

    def __init__(
        self,
        steam_path: str | None = None,
        timeout_sec: float = 8.0,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.steam_path = steam_path
        self.timeout_sec = timeout_sec

    def run(self) -> None:
        try:
            ok = safe_close_steam(steam_path=self.steam_path, timeout_sec=self.timeout_sec)
            if not self.is_cancelled():
                self.closed.emit(ok)
        except Exception as exc:
            logger.error("CloseSteamWorker error: %s", exc)
            if not self.is_cancelled():
                self.closed.emit(False)


class ScanWorker(CancellableWorker):
    """Asynchronously discovers games and maps existing Steam shortcuts & local grid covers."""

    scan_finished = pyqtSignal(list, set, dict)  # type: ignore[call-arg]

    def __init__(
        self,
        game_folders: list[str],
        steam_path: str | None,
        user_id: str | None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.game_folders = list(game_folders)
        self.steam_path = steam_path
        self.user_id = user_id

    def run(self) -> None:
        try:
            if self.is_cancelled():
                return
            games: list[DiscoveredGame] = scan_standalone_games(
                self.game_folders, include_launchers=True
            )
            if self.is_cancelled():
                return

            existing_exes: set[str] = set()
            if self.steam_path and self.user_id:
                vdf_path = os.path.join(
                    self.steam_path, "userdata", str(self.user_id), "config", "shortcuts.vdf"
                )
                data = load_shortcuts_vdf(vdf_path)
                for item in data.get("shortcuts", {}).values():
                    if isinstance(item, dict):
                        exe_val = item.get("Exe", "")
                        if isinstance(exe_val, str) and exe_val.strip():
                            existing_exes.add(normalize_path_key(exe_val))

            if self.is_cancelled():
                return

            covers_map: dict[str, str] = {}
            grid_dir = (
                os.path.join(self.steam_path, "userdata", str(self.user_id), "config", "grid")
                if self.steam_path and self.user_id
                else None
            )
            if grid_dir and os.path.isdir(grid_dir):
                for game in games:
                    if self.is_cancelled():
                        return
                    grid_id, _, grid_id_64 = calculate_steam_ids(game.exe_path, game.clean_name)
                    for candidate in (f"{grid_id}p.png", f"{grid_id_64}p.png", f"{grid_id}.png"):
                        cand_path = os.path.join(grid_dir, candidate)
                        if os.path.isfile(cand_path) and os.path.getsize(cand_path) > 0:
                            covers_map[game.exe_path] = cand_path
                            break

            if not self.is_cancelled():
                self.scan_finished.emit(games, existing_exes, covers_map)
        except Exception as exc:
            logger.error("ScanWorker error: %s", exc)
            if not self.is_cancelled():
                self.scan_finished.emit([], set(), {})


class SyncWorker(CancellableWorker):
    """Executes the unified 2-phase synchronization engine off the UI thread."""

    progress_changed = pyqtSignal(int, int, str)  # type: ignore[call-arg]
    log_message = pyqtSignal(str)  # type: ignore[call-arg]
    sync_finished = pyqtSignal(object)  # type: ignore[call-arg]

    def __init__(self, options: SyncOptions, parent=None) -> None:
        super().__init__(parent)
        self.options = options

    def run(self) -> None:
        try:
            report = run_synchronization(
                options=self.options,
                progress_cb=lambda cur, tot, txt: self.progress_changed.emit(cur, tot, txt),
                log_cb=lambda msg: self.log_message.emit(msg),
                cancel_event=self.cancel_event,
            )
        except Exception as exc:
            logger.exception("Unhandled error in SyncWorker")
            report = SyncReport(success=False, message=f"Unexpected sync error: {exc}")
        if not self.is_cancelled():
            self.sync_finished.emit(report)


class CoverVariantsWorker(CancellableWorker):
    """Fetches selectable cover artwork variants asynchronously."""

    variants_ready = pyqtSignal(list)  # type: ignore[call-arg]

    def __init__(
        self,
        clean_name: str,
        game_folder: str = "",
        sgdb_key: str = "",
        lang: str = "en",
        local_label: str = "Local",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.clean_name = clean_name
        self.game_folder = game_folder
        self.sgdb_key = sgdb_key
        self.lang = lang
        self.local_label = local_label

    def run(self) -> None:
        try:
            variants = fetch_cover_variants(
                clean_name=self.clean_name,
                game_folder=self.game_folder,
                sgdb_key=self.sgdb_key,
                lang=self.lang,
                local_source_label=self.local_label,
                cancel_event=self.cancel_event,
            )
        except Exception as exc:
            logger.debug("CoverVariantsWorker error: %s", exc)
            variants = []
        if not self.is_cancelled():
            self.variants_ready.emit(variants)


class CoverDownloadWorker(CancellableWorker):
    """Downloads/normalizes a selected remote cover off the UI thread."""

    cover_saved = pyqtSignal(str)  # type: ignore[call-arg]
    cover_failed = pyqtSignal()  # type: ignore[call-arg]

    def __init__(self, variant: CoverVariant, parent=None) -> None:
        super().__init__(parent)
        self.variant = variant

    def run(self) -> None:
        if self.is_cancelled():
            return
        try:
            raw_bytes = self.variant.thumb_bytes
            if not raw_bytes and self.variant.url and is_safe_artwork_url(self.variant.url):
                resp = safe_requests_get(
                    self.variant.url,
                    timeout=(4.0, 8.0),
                    max_retries=1,
                    cancel_event=self.cancel_event,
                )
                if resp and resp.status_code == 200:
                    raw_bytes = resp.content

            if not raw_bytes or self.is_cancelled():
                if not self.is_cancelled():
                    self.cover_failed.emit()
                return

            cache_dir = get_covers_cache_dir()
            fname = f"cover_custom_{os.getpid()}_{time.time_ns()}p.png"
            out_path = str(cache_dir / fname)
            if convert_and_save_image(raw_bytes, out_path, is_logo=False, min_size_bytes=500):
                if not self.is_cancelled():
                    self.cover_saved.emit(out_path)
            elif not self.is_cancelled():
                self.cover_failed.emit()
        except Exception as exc:
            logger.warning("CoverDownloadWorker failed: %s", exc)
            if not self.is_cancelled():
                self.cover_failed.emit()

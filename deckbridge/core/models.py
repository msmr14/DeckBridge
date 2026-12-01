"""Core data models for DeckBridge."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any


@dataclass
class DiscoveredGame:
    """Unified representation of a non-Steam game discovered from any source."""

    name: str
    exe_path: str
    start_dir: str = ""
    source: str = "Standalone"
    clean_name: str = ""
    folder_name: str = ""
    folder_path: str = ""
    exe_name: str = ""
    exe_size: int = 0
    launch_options: str = ""
    app_id_str: str = ""
    game_id: str = ""
    tags: list[str] = field(default_factory=list)
    custom_cover_path: str | None = None
    cover_path: str | None = None
    is_registered: bool = False
    selected: bool = True
    grid_id: int | None = None
    vdf_appid: int | None = None
    grid_id_64: int | None = None
    steam_appid: int | None = None

    def __post_init__(self) -> None:
        from deckbridge.core.naming import clean_game_name

        raw_exe = self.exe_path.replace("\0", "").strip().strip("\"'") if self.exe_path else ""
        self.exe_path = os.path.normpath(raw_exe) if raw_exe else ""

        raw_start = self.start_dir.replace("\0", "").strip().strip("\"'") if self.start_dir else ""
        if raw_start:
            self.start_dir = os.path.normpath(raw_start)
        elif self.exe_path:
            self.start_dir = os.path.dirname(self.exe_path)
        else:
            self.start_dir = ""

        if not self.folder_path:
            self.folder_path = self.start_dir
        else:
            self.folder_path = os.path.normpath(
                self.folder_path.replace("\0", "").strip().strip("\"'")
            )

        if not self.folder_name:
            self.folder_name = self.name or os.path.basename(self.folder_path)

        if not self.clean_name:
            self.clean_name = clean_game_name(self.name) if self.name else "Unknown Game"
        else:
            self.clean_name = self.clean_name.replace("\0", "").strip() or "Unknown Game"

        if not self.exe_name and self.exe_path:
            self.exe_name = os.path.basename(self.exe_path)

        if self.exe_size <= 0 and self.exe_path and os.path.isfile(self.exe_path):
            try:
                self.exe_size = os.path.getsize(self.exe_path)
            except OSError:
                self.exe_size = 0

    @property
    def launcher(self) -> str:
        return self.source

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "clean_name": self.clean_name,
            "folder_name": self.folder_name,
            "folder_path": self.folder_path,
            "exe_name": self.exe_name,
            "exe_path": self.exe_path,
            "start_dir": self.start_dir,
            "source": self.source,
            "launcher": self.source,
            "exe_size": self.exe_size,
            "launch_options": self.launch_options,
            "app_id_str": self.app_id_str,
            "game_id": self.game_id,
            "tags": list(self.tags),
            "custom_cover_path": self.custom_cover_path,
            "cover_path": self.cover_path,
            "is_registered": self.is_registered,
            "selected": self.selected,
            "grid_id": self.grid_id,
            "vdf_appid": self.vdf_appid,
            "grid_id_64": self.grid_id_64,
            "steam_appid": self.steam_appid,
        }


@dataclass(frozen=True)
class SteamUser:
    """Represents a Steam account detected in userdata/ and loginusers.vdf."""

    account_id: str
    steamid64: str = ""
    persona_name: str = ""
    account_name: str = ""
    auto_login: bool = False
    most_recent: bool = False
    timestamp: int = 0
    is_active: bool = False
    is_stub: bool = False

    @property
    def display_name(self) -> str:
        return self.persona_name or f"User {self.account_id}"


@dataclass
class SyncOptions:
    """Configuration for a synchronization transaction."""

    game_folders: list[str]
    steam_path: str | None = None
    steam_user_id: str | None = None
    download_artwork: bool = True
    backup_shortcuts: bool = True
    dry_run: bool = False
    steamgriddb_key: str = ""
    auto_steam_lifecycle: bool = False
    restart_steam: bool = True
    include_launchers: bool = True
    selected_games: list[DiscoveredGame] | None = None
    max_artwork_workers: int = 4


@dataclass
class SyncReport:
    """Structured result returned after a synchronization cycle."""

    success: bool = False
    message: str = ""
    steam_running: bool = False
    gamescope_blocked: bool = False
    steam_path: str | None = None
    user_id: str | None = None
    shortcuts_path: str | None = None
    games_found: list[DiscoveredGame] = field(default_factory=list)
    games_added: int = 0
    art_downloaded: int = 0
    was_restarted: bool = False
    verification: str = ""
    cancelled: bool = False


@dataclass
class CoverVariant:
    """Represents a selectable poster candidate in the Cover Selector dialog."""

    source: str
    url: str
    is_local: bool = False
    thumb_url: str | None = None
    thumb_bytes: bytes | None = None
    appid: int | None = None

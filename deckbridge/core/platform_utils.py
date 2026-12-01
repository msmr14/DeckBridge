"""Cross-platform filesystem, subprocess, resource, and logging utilities."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from deckbridge.version import APP_NAME

logger = logging.getLogger("DeckBridge.Platform")

# Environment variables injected by PyInstaller or desktop Qt sessions that must
# never leak into external host subprocesses (steam, flatpak, xdg-open, dolphin).
_STRIPPED_QT_ENV_KEYS = (
    "QT_PLUGIN_PATH",
    "QT_QPA_PLATFORM_PLUGIN_PATH",
    "QML2_IMPORT_PATH",
    "QML_IMPORT_PATH",
    "QT_QPA_PLATFORMTHEME",
    "QT_STYLE_OVERRIDE",
)


def is_windows() -> bool:
    return sys.platform == "win32"


def is_linux() -> bool:
    return sys.platform.startswith("linux")


def is_macos() -> bool:
    return sys.platform == "darwin"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def get_base_dir() -> Path:
    """Returns the application bundle root (PyInstaller _MEIPASS or repo root)."""
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
        return Path(sys.executable).resolve().parent
    # deckbridge/core/platform_utils.py -> repo root is 3 levels up
    return Path(__file__).resolve().parent.parent.parent


def get_resource_path(rel_path: str) -> Path:
    """Resolves a bundled asset path safely across source, onedir, and AppImage builds."""
    candidates = [
        get_base_dir() / rel_path,
        Path(sys.executable).resolve().parent / rel_path,
        Path(__file__).resolve().parent.parent.parent / rel_path,
    ]
    for cand in candidates:
        if cand.exists():
            return cand
    return candidates[0]


def get_app_data_dir() -> Path:
    """Returns the writable per-user data directory for DeckBridge."""
    if is_windows():
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    elif is_macos():
        base = str(Path.home() / "Library" / "Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    data_dir = Path(base) / APP_NAME
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.debug("Could not create app data directory %s: %s", data_dir, exc)
    return data_dir


def get_covers_cache_dir() -> Path:
    """Returns the per-user cover artwork cache directory."""
    cache_dir = get_app_data_dir() / "covers_cache"
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.debug("Could not create covers cache dir %s: %s", cache_dir, exc)
    return cache_dir


def get_logs_dir() -> Path:
    """Returns the per-user rotating log directory."""
    logs_dir = get_app_data_dir() / "logs"
    try:
        logs_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.debug("Could not create logs dir %s: %s", logs_dir, exc)
    return logs_dir


def normalize_path_key(path: str) -> str:
    """
    Normalizes a filesystem path for deduplication and comparison.
    Preserves case on case-sensitive filesystems (Linux) and folds case on Windows.
    """
    if not path:
        return ""
    cleaned = path.replace("\0", "").strip().strip("\"'")
    if not cleaned:
        return ""
    return os.path.normcase(os.path.normpath(cleaned))


def sanitize_path_string(path: str) -> str:
    """Strips null bytes and surrounding quotes and normalizes separators."""
    if not path:
        return ""
    cleaned = path.replace("\0", "").strip().strip("\"'")
    return os.path.normpath(cleaned) if cleaned else ""


def get_clean_subprocess_env() -> dict[str, str]:
    """
    Returns an environment dict safe for launching external host binaries
    (steam, flatpak, xdg-open, dolphin, pgrep) from inside a PyInstaller bundle or AppImage.

    Prevents bundled shared libraries (LD_LIBRARY_PATH / _MEIPASS) and Qt variables
    from poisoning host binaries and causing symbol lookup or GLIBC crashes.
    """
    env = dict(os.environ)

    if is_windows():
        return env

    # Restore original LD_LIBRARY_PATH captured by AppRun or PyInstaller bootloader
    if "DECKBRIDGE_ORIG_LD_LIBRARY_PATH" in env:
        orig_ld = env.pop("DECKBRIDGE_ORIG_LD_LIBRARY_PATH")
        if orig_ld:
            env["LD_LIBRARY_PATH"] = orig_ld
        else:
            env.pop("LD_LIBRARY_PATH", None)
    elif "LD_LIBRARY_PATH_ORIG" in env:
        orig_ld = env.pop("LD_LIBRARY_PATH_ORIG")
        if orig_ld:
            env["LD_LIBRARY_PATH"] = orig_ld
        else:
            env.pop("LD_LIBRARY_PATH", None)
    elif is_frozen():
        # Filter out PyInstaller _MEIPASS / AppDir entries from LD_LIBRARY_PATH
        meipass = getattr(sys, "_MEIPASS", "")
        appdir = env.get("APPDIR", "")
        cur_ld = env.get("LD_LIBRARY_PATH", "")
        if cur_ld:
            kept = [
                entry
                for entry in cur_ld.split(os.pathsep)
                if entry
                and (not meipass or not entry.startswith(meipass))
                and (not appdir or not entry.startswith(appdir))
            ]
            if kept:
                env["LD_LIBRARY_PATH"] = os.pathsep.join(kept)
            else:
                env.pop("LD_LIBRARY_PATH", None)

    for key in _STRIPPED_QT_ENV_KEYS:
        env.pop(key, None)

    # Do not pass AppImage internal mount paths into launched host apps
    for appimage_key in ("APPIMAGE", "APPDIR", "ARGV0", "OWD"):
        env.pop(appimage_key, None)

    return env


def open_directory(path: str) -> bool:
    """Opens a directory in the native file manager safely without env poisoning."""
    if not path or not os.path.isdir(path):
        return False
    norm = os.path.normpath(os.path.abspath(path))
    try:
        if sys.platform == "win32":
            if hasattr(os, "startfile"):
                os.startfile(norm)
                return True
            subprocess.Popen(["explorer.exe", norm], shell=False)
            return True
        if is_macos():
            subprocess.Popen(["open", norm], env=get_clean_subprocess_env())
            return True
        subprocess.Popen(
            ["xdg-open", norm],
            env=get_clean_subprocess_env(),
            start_new_session=True,
        )
        return True
    except Exception as exc:
        logger.warning("Cannot open directory %s: %s", norm, exc)
        return False


def open_url(url: str) -> bool:
    """Opens an HTTP(S) URL in the default browser with sanitized subprocess env."""
    if not url or not url.startswith(("https://", "http://")):
        return False
    try:
        if sys.platform == "win32" and hasattr(os, "startfile"):
            os.startfile(url)
            return True
        if is_macos():
            subprocess.Popen(["open", url], env=get_clean_subprocess_env())
            return True
        subprocess.Popen(
            ["xdg-open", url],
            env=get_clean_subprocess_env(),
            start_new_session=True,
        )
        return True
    except Exception as exc:
        logger.warning("Cannot open URL %s: %s", url, exc)
        return False


def setup_logging(verbose: bool = False, log_to_file: bool = True) -> logging.Logger:
    """
    Configures root DeckBridge logging with optional rotating file handler
    and installs a global excepthook for post-mortem diagnostics.
    """
    root_logger = logging.getLogger("DeckBridge")
    level = logging.DEBUG if verbose else logging.INFO
    root_logger.setLevel(level)

    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    if not any(isinstance(h, logging.StreamHandler) for h in root_logger.handlers):
        stream_handler = logging.StreamHandler()
        stream_handler.setLevel(level)
        stream_handler.setFormatter(formatter)
        root_logger.addHandler(stream_handler)

    if log_to_file and not any(
        isinstance(h, RotatingFileHandler) for h in root_logger.handlers
    ):
        try:
            log_file = get_logs_dir() / "deckbridge.log"
            file_handler = RotatingFileHandler(
                log_file,
                maxBytes=2 * 1024 * 1024,
                backupCount=3,
                encoding="utf-8",
            )
            file_handler.setLevel(logging.DEBUG)
            file_handler.setFormatter(formatter)
            root_logger.addHandler(file_handler)
        except OSError as exc:
            root_logger.debug("Could not initialize file logging: %s", exc)

    def _excepthook(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        root_logger.critical("Unhandled exception", exc_info=(exc_type, exc_value, exc_tb))

    sys.excepthook = _excepthook
    return root_logger


def prune_covers_cache(max_files: int = 150) -> int:
    """Removes oldest temporary cover cache files when the cache exceeds max_files."""
    cache_dir = get_covers_cache_dir()
    if not cache_dir.is_dir():
        return 0
    try:
        files = sorted(
            (p for p in cache_dir.iterdir() if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return 0

    removed = 0
    for stale in files[max_files:]:
        try:
            stale.unlink()
            removed += 1
        except OSError:
            pass
    return removed

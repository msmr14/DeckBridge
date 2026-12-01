"""Steam installation discovery, user profile parsing, and process lifecycle management."""

from __future__ import annotations

import ctypes
import logging
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import vdf

from deckbridge.core.models import SteamUser
from deckbridge.core.platform_utils import get_clean_subprocess_env, is_windows
from deckbridge.core.vdf_store import is_safe_steam_user_id

logger = logging.getLogger("DeckBridge.Lifecycle")

STEAM_WIN_PROCESSES: frozenset[str] = frozenset(
    {"steam.exe", "steamwebhelper.exe", "steamservice.exe"}
)
STEAM_UNIX_PROCESSES: frozenset[str] = frozenset({"steam", "steamwebhelper"})

# Win32 process creation flags
CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000


class _PROCESSENTRY32(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_ulong),
        ("cntUsage", ctypes.c_ulong),
        ("th32ProcessID", ctypes.c_ulong),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", ctypes.c_ulong),
        ("cntThreads", ctypes.c_ulong),
        ("th32ParentProcessID", ctypes.c_ulong),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.c_ulong),
        ("szExeFile", ctypes.c_char * 260),
    ]


def _enum_steam_processes_win32() -> list[tuple[int, str]]:
    """Enumerates running Steam (pid, exe_name) pairs via Win32 Toolhelp32Snapshot."""
    results: list[tuple[int, str]] = []
    try:
        k32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        th32cs_snapprocess = 0x00000002

        k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        k32.CreateToolhelp32Snapshot.argtypes = [ctypes.c_ulong, ctypes.c_ulong]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.Process32First.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        k32.Process32Next.argtypes = [ctypes.c_void_p, ctypes.c_void_p]

        handle = k32.CreateToolhelp32Snapshot(th32cs_snapprocess, 0)
        invalid_handle = ctypes.c_void_p(-1).value
        if handle not in (-1, None, 0, invalid_handle):
            try:
                pe = _PROCESSENTRY32()
                pe.dwSize = ctypes.sizeof(_PROCESSENTRY32)
                if k32.Process32First(handle, ctypes.byref(pe)):
                    while True:
                        exe_name = pe.szExeFile.decode("utf-8", errors="ignore").lower()
                        if exe_name in STEAM_WIN_PROCESSES:
                            results.append((int(pe.th32ProcessID), exe_name))
                        if not k32.Process32Next(handle, ctypes.byref(pe)):
                            break
                return results
            finally:
                k32.CloseHandle(handle)
    except Exception as exc:
        logger.debug("Win32 Toolhelp32Snapshot failed: %s", exc)

    # Fallback to tasklist
    try:
        proc = subprocess.run(
            ["tasklist", "/NH", "/FO", "CSV"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
            creationflags=CREATE_NO_WINDOW,
        )
        for line in proc.stdout.splitlines():
            parts = [p.strip('"') for p in line.split(",")]
            if len(parts) >= 2:
                exe_low = parts[0].lower()
                if exe_low in STEAM_WIN_PROCESSES:
                    pid = int(parts[1]) if parts[1].isdigit() else 0
                    results.append((pid, exe_low))
    except Exception as exc:
        logger.debug("tasklist fallback failed: %s", exc)

    return results


def _enum_steam_processes_unix() -> list[tuple[int, str]]:
    """Enumerates running Steam (pid, comm) pairs via /proc (Linux) or pgrep fallback."""
    results: list[tuple[int, str]] = []

    if os.path.isdir("/proc"):
        try:
            for entry in os.listdir("/proc"):
                if not entry.isdigit():
                    continue
                comm_path = os.path.join("/proc", entry, "comm")
                try:
                    with open(comm_path, encoding="utf-8", errors="ignore") as fh:
                        comm = fh.read().strip().lower()
                    if comm in STEAM_UNIX_PROCESSES:
                        results.append((int(entry), comm))
                except OSError:
                    continue
            return results
        except OSError:
            pass

    # macOS / non-procfs fallback
    clean_env = get_clean_subprocess_env()
    for target in ("steam", "steam_osx", "steamwebhelper"):
        try:
            res = subprocess.run(
                ["pgrep", "-x", target],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
                env=clean_env,
            )
            if res.returncode == 0 and res.stdout:
                for line in res.stdout.splitlines():
                    if line.strip().isdigit():
                        results.append((int(line.strip()), target))
        except Exception:
            continue
    return results


def get_running_steam_processes() -> list[str]:
    """Returns process names for currently running Steam processes."""
    entries = _enum_steam_processes_win32() if is_windows() else _enum_steam_processes_unix()
    return [name for _, name in entries]


def get_running_steam_pids() -> set[int]:
    """Returns PIDs for currently running Steam processes."""
    entries = _enum_steam_processes_win32() if is_windows() else _enum_steam_processes_unix()
    return {pid for pid, _ in entries if pid > 0}


def is_steam_fully_closed() -> bool:
    """Returns True when no critical Steam client processes are running."""
    procs = get_running_steam_processes()
    critical: tuple[str, ...] = (
        ("steam.exe", "steamwebhelper.exe")
        if is_windows()
        else ("steam", "steam_osx", "steamwebhelper")
    )
    return not any(p in critical for p in procs)


def is_steam_running() -> bool:
    """Returns True if any critical Steam client process is active."""
    return not is_steam_fully_closed()


def is_gamescope_session() -> bool:
    """
    Detects whether DeckBridge is running inside a SteamOS Gaming Mode
    (Gamescope) session, where shutting down Steam terminates the entire session.
    """
    if is_windows():
        return False
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
    if "gamescope" in desktop or os.environ.get("GAMESCOPE_WAYLAND_DISPLAY"):
        return True
    return os.environ.get("SteamGamepadUI") == "1"


def is_big_picture_mode_running() -> bool:
    """Detects whether Steam Big Picture / GamepadUI is currently active."""
    pids = get_running_steam_pids()
    if not pids:
        return False

    if sys.platform != "win32":
        if os.path.isdir("/proc"):
            for pid in pids:
                cmd_file = os.path.join("/proc", str(pid), "cmdline")
                try:
                    with open(cmd_file, "rb") as fh:
                        cmd = fh.read().decode("utf-8", errors="ignore").lower()
                    if "-gamepadui" in cmd or "-tenfoot" in cmd:
                        return True
                except OSError:
                    continue
        return is_gamescope_session()

    try:
        user32 = ctypes.windll.user32
        for cls in ("CUIEngineWin32", "SPUIWindow", "SDL_app"):
            hwnd = user32.FindWindowW(cls, None)
            if hwnd:
                win_pid = ctypes.c_ulong(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(win_pid))
                if win_pid.value in pids:
                    return True
    except Exception:
        pass
    return False


def get_steam_path() -> str | None:
    """Locates the active Steam installation directory on Linux, macOS, or Windows."""
    if sys.platform != "win32":
        home = Path.home()
        if sys.platform == "darwin":
            candidates = [home / "Library" / "Application Support" / "Steam"]
        else:
            candidates = [
                home / ".local" / "share" / "Steam",
                home / ".steam" / "steam",
                home / ".steam" / "root",
                home / ".var" / "app" / "com.valvesoftware.Steam" / ".local" / "share" / "Steam",
                home / ".var" / "app" / "com.valvesoftware.Steam" / ".steam" / "steam",
                home / ".var" / "app" / "com.valvesoftware.Steam" / "data" / "Steam",
                home / "snap" / "steam" / "common" / ".local" / "share" / "Steam",
            ]
        # Prefer directories that actually contain userdata/
        for cand in candidates:
            if (cand / "userdata").is_dir():
                return str(cand.resolve() if cand.is_symlink() else cand)
        for cand in candidates:
            if cand.is_dir():
                return str(cand.resolve() if cand.is_symlink() else cand)
        return None

    # Windows registry discovery
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            val, _ = winreg.QueryValueEx(key, "SteamPath")
            path = os.path.normpath(str(val))
            if os.path.isdir(path):
                return path
    except Exception:
        pass

    try:
        import winreg

        for subkey in (r"SOFTWARE\WOW6432Node\Valve\Steam", r"SOFTWARE\Valve\Steam"):
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, subkey) as key:
                    val, _ = winreg.QueryValueEx(key, "InstallPath")
                    path = os.path.normpath(str(val))
                    if os.path.isdir(path):
                        return path
            except OSError:
                continue
    except Exception:
        pass

    for fallback in (
        r"C:\Program Files (x86)\Steam",
        r"C:\Program Files\Steam",
        r"D:\Steam",
        r"E:\Steam",
    ):
        if os.path.isdir(fallback):
            return os.path.normpath(fallback)

    return None


def get_steam_users_info(steam_path: str) -> list[SteamUser]:
    """Parses loginusers.vdf and userdata/ to list all valid Steam accounts."""
    userdata_dir = os.path.join(steam_path, "userdata")
    if not os.path.isdir(userdata_dir):
        return []

    try:
        user_folders = {
            d
            for d in os.listdir(userdata_dir)
            if is_safe_steam_user_id(d) and os.path.isdir(os.path.join(userdata_dir, d))
        }
    except OSError:
        user_folders = set()

    parsed_meta: dict[str, dict[str, Any]] = {}
    loginusers_file = os.path.join(steam_path, "config", "loginusers.vdf")
    if os.path.isfile(loginusers_file):
        try:
            with open(loginusers_file, encoding="utf-8", errors="ignore") as fh:
                data = vdf.loads(fh.read())
            users_block: dict[str, Any] = {}
            if isinstance(data, dict):
                for key, val in data.items():
                    if str(key).lower() == "users" and isinstance(val, dict):
                        users_block = val
                        break
            for sid64_str, uinfo in users_block.items():
                if not isinstance(uinfo, dict):
                    continue
                try:
                    sid64 = int(sid64_str)
                    acc_id = str(sid64 & 0xFFFFFFFF)
                except ValueError:
                    continue
                u_low = {str(k).lower(): v for k, v in uinfo.items()}
                try:
                    ts = int(u_low.get("timestamp", 0))
                except (ValueError, TypeError):
                    ts = 0
                parsed_meta[acc_id] = {
                    "steamid64": sid64_str,
                    "persona_name": str(u_low.get("personaname", "")),
                    "account_name": str(u_low.get("accountname", "")),
                    "auto_login": str(u_low.get("autologin", "0")) == "1",
                    "most_recent": str(u_low.get("mostrecent", "0")) == "1",
                    "timestamp": ts,
                }
        except Exception as exc:
            logger.warning("Error parsing loginusers.vdf: %s", exc)

    raw_list: list[dict[str, Any]] = []
    for folder_id in sorted(user_folders):
        if folder_id in parsed_meta:
            meta = parsed_meta[folder_id]
            raw_list.append(
                {
                    "account_id": folder_id,
                    "steamid64": meta["steamid64"],
                    "persona_name": meta["persona_name"],
                    "account_name": meta["account_name"],
                    "auto_login": meta["auto_login"],
                    "most_recent": meta["most_recent"],
                    "timestamp": meta["timestamp"],
                    "is_stub": False,
                }
            )
        else:
            has_localcfg = os.path.isfile(
                os.path.join(userdata_dir, folder_id, "config", "localconfig.vdf")
            )
            raw_list.append(
                {
                    "account_id": folder_id,
                    "steamid64": "",
                    "persona_name": f"User {folder_id}",
                    "account_name": folder_id,
                    "auto_login": False,
                    "most_recent": False,
                    "timestamp": 0,
                    "is_stub": not has_localcfg,
                }
            )

    active_id: str | None = None
    for item in raw_list:
        if item["auto_login"]:
            active_id = item["account_id"]
            break
    if not active_id:
        for item in raw_list:
            if item["most_recent"]:
                active_id = item["account_id"]
                break
    if not active_id:
        best_ts = -1
        for item in raw_list:
            if item["timestamp"] > best_ts and item["timestamp"] > 0:
                best_ts = item["timestamp"]
                active_id = item["account_id"]
    if not active_id and raw_list:

        def _safe_mtime(acc_id: str) -> float:
            try:
                return os.path.getmtime(os.path.join(userdata_dir, acc_id))
            except OSError:
                return 0.0

        raw_list.sort(
            key=lambda x: (not x["is_stub"], _safe_mtime(x["account_id"])),
            reverse=True,
        )
        active_id = raw_list[0]["account_id"]

    users = [
        SteamUser(
            account_id=item["account_id"],
            steamid64=item["steamid64"],
            persona_name=item["persona_name"],
            account_name=item["account_name"],
            auto_login=item["auto_login"],
            most_recent=item["most_recent"],
            timestamp=item["timestamp"],
            is_active=(item["account_id"] == active_id),
            is_stub=item["is_stub"],
        )
        for item in raw_list
    ]
    users.sort(key=lambda u: (u.is_active, not u.is_stub, u.timestamp), reverse=True)
    return users


def get_active_steam_user(steam_path: str | None = None) -> str | None:
    """Returns the active numeric Steam32 Account ID for the given Steam directory."""
    sp = steam_path or get_steam_path()
    if not sp:
        return None
    users = get_steam_users_info(sp)
    for user in users:
        if user.is_active and is_safe_steam_user_id(user.account_id):
            return user.account_id
    for user in users:
        if is_safe_steam_user_id(user.account_id):
            return user.account_id
    return None


def _build_unix_steam_command(steam_path: str | None) -> list[str]:
    """Resolves the proper native or Flatpak Steam launch command on Linux/macOS."""
    if sys.platform == "darwin":
        return ["open", "-a", "Steam", "--args"]
    if steam_path and "com.valvesoftware.Steam" in steam_path and shutil.which("flatpak"):
        return ["flatpak", "run", "com.valvesoftware.Steam"]
    if steam_path and os.path.isfile(os.path.join(steam_path, "steam.sh")):
        return [os.path.join(steam_path, "steam.sh")]
    if shutil.which("steam"):
        return ["steam"]
    if steam_path and os.path.isfile(os.path.join(steam_path, "steam")):
        return [os.path.join(steam_path, "steam")]
    if shutil.which("flatpak"):
        return ["flatpak", "run", "com.valvesoftware.Steam"]
    return ["steam"]


def request_steam_shutdown(steam_path: str | None = None) -> bool:
    """Sends a graceful shutdown request to Steam without force-killing."""
    sp = steam_path or get_steam_path()

    if not is_windows():
        clean_env = get_clean_subprocess_env()
        cmds: list[list[str]] = []
        if sp and "com.valvesoftware.Steam" in sp and shutil.which("flatpak"):
            cmds.append(["flatpak", "run", "com.valvesoftware.Steam", "-shutdown"])
        if sp and os.path.isfile(os.path.join(sp, "steam.sh")):
            cmds.append([os.path.join(sp, "steam.sh"), "-shutdown"])
        if shutil.which("steam"):
            cmds.append(["steam", "-shutdown"])

        for cmd in cmds:
            try:
                res = subprocess.run(
                    cmd,
                    capture_output=True,
                    timeout=5,
                    check=False,
                    env=clean_env,
                )
                if res.returncode == 0:
                    return True
            except Exception as exc:
                logger.debug("Graceful Unix shutdown failed (%s): %s", cmd, exc)

        try:
            res = subprocess.run(
                ["pkill", "-TERM", "-x", "steam"],
                capture_output=True,
                timeout=3,
                check=False,
                env=clean_env,
            )
            return res.returncode == 0
        except Exception:
            return False

    if sp:
        steam_exe = os.path.normpath(os.path.join(sp, "steam.exe"))
        if os.path.isfile(steam_exe):
            try:
                subprocess.run(
                    [steam_exe, "-shutdown"],
                    capture_output=True,
                    creationflags=CREATE_NO_WINDOW,
                    timeout=5,
                    check=False,
                )
                return True
            except Exception as exc:
                logger.warning("Failed to execute steam.exe -shutdown: %s", exc)

    try:
        subprocess.run(
            ["taskkill", "/IM", "steam.exe"],
            capture_output=True,
            creationflags=CREATE_NO_WINDOW,
            timeout=5,
            check=False,
        )
        return True
    except Exception as exc:
        logger.warning("Graceful taskkill failed: %s", exc)
        return False


def wait_for_steam_shutdown(timeout_sec: float = 15.0, poll_interval: float = 0.25) -> bool:
    """Polls until all critical Steam processes have exited or timeout expires."""
    deadline = time.monotonic() + timeout_sec
    start = time.monotonic()
    while time.monotonic() < deadline:
        if is_steam_fully_closed():
            logger.info("Steam closed gracefully in %.2fs", time.monotonic() - start)
            return True
        time.sleep(poll_interval)
    logger.warning("Timed out waiting %.1fs for Steam shutdown.", timeout_sec)
    return False


def safe_close_steam(
    steam_path: str | None = None,
    timeout_sec: float = 8.0,
    allow_force_kill: bool = True,
) -> bool:
    """
    Gracefully shuts down Steam via `-shutdown` and waits up to `timeout_sec`.
    Falls back to forced termination only if `allow_force_kill=True` and graceful exit fails.
    Refuses to kill Steam inside a SteamOS Gamescope Gaming Mode session.
    """
    if is_steam_fully_closed():
        return True

    if is_gamescope_session():
        logger.warning(
            "Detected SteamOS Gamescope Gaming Mode session; aborting automatic Steam shutdown."
        )
        return False

    request_steam_shutdown(steam_path)
    if wait_for_steam_shutdown(timeout_sec=timeout_sec, poll_interval=0.25):
        return True

    if not allow_force_kill:
        return False

    logger.warning("Graceful shutdown timed out; applying forced termination fallback.")
    if not is_windows():
        clean_env = get_clean_subprocess_env()
        for proc_name in ("steam", "steamwebhelper"):
            try:
                subprocess.run(
                    ["pkill", "-9", "-x", proc_name],
                    capture_output=True,
                    timeout=3,
                    check=False,
                    env=clean_env,
                )
            except Exception as exc:
                logger.debug("pkill -9 %s error: %s", proc_name, exc)
        time.sleep(0.3)
        return is_steam_fully_closed()

    for proc_name in STEAM_WIN_PROCESSES:
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/IM", proc_name],
                capture_output=True,
                creationflags=CREATE_NO_WINDOW,
                timeout=3,
                check=False,
            )
        except Exception as exc:
            logger.debug("taskkill /F %s error: %s", proc_name, exc)
    time.sleep(0.3)
    return is_steam_fully_closed()


def launch_steam(steam_path: str | None = None, big_picture: bool = False) -> bool:
    """Launches Steam detached from the current process tree with clean environment."""
    sp = steam_path or get_steam_path()

    if not is_windows():
        args = _build_unix_steam_command(sp)
        if big_picture:
            args.append("-gamepadui")
        elif sys.platform == "darwin" and args[-1] == "--args":
            args = args[:-1]
        try:
            subprocess.Popen(
                args,
                start_new_session=True,
                env=get_clean_subprocess_env(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            logger.info("Launched Steam on Unix (%s, big_picture=%s)", args[0], big_picture)
            return True
        except Exception as exc:
            logger.error("Failed to launch Steam on Unix: %s", exc)
            return False

    if not sp:
        logger.error("Cannot launch Steam: Steam path not found.")
        return False
    steam_exe = os.path.normpath(os.path.join(sp, "steam.exe"))
    if not os.path.isfile(steam_exe):
        logger.error("Cannot launch Steam: %s not found.", steam_exe)
        return False

    args = [steam_exe]
    if big_picture:
        args.append("-gamepadui")

    base_flags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    for flags in (base_flags | CREATE_BREAKAWAY_FROM_JOB, base_flags):
        try:
            subprocess.Popen(args, creationflags=flags)
            logger.info("Launched Steam on Windows (big_picture=%s)", big_picture)
            return True
        except OSError:
            continue
    return False

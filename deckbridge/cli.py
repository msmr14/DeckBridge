"""Command-line interface for DeckBridge."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from deckbridge.core.config import get_default_game_folders
from deckbridge.core.models import SyncOptions
from deckbridge.core.platform_utils import is_windows, setup_logging
from deckbridge.core.sync_engine import run_synchronization
from deckbridge.version import APP_NAME, APP_VERSION


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="deckbridge",
        description=f"{APP_NAME} v{APP_VERSION} — Non-Steam Game Importer & Artwork Sync",
    )
    parser.add_argument(
        "folders",
        nargs="*",
        help="Root game directories to scan (defaults to auto-detected folders)",
    )
    parser.add_argument("--steam-path", help="Explicit Steam installation directory")
    parser.add_argument("--user-id", help="Target numeric Steam32 Account ID")
    parser.add_argument("--sgdb-key", default="", help="Optional SteamGridDB API key")
    parser.add_argument("--no-art", action="store_true", help="Skip downloading artwork")
    parser.add_argument("--no-backup", action="store_true", help="Skip rotating shortcuts.vdf.bak")
    parser.add_argument("--no-launchers", action="store_true", help="Disable launcher auto-scanners")
    parser.add_argument(
        "--auto-lifecycle",
        action="store_true",
        help="Gracefully close Steam before commit and relaunch afterwards",
    )
    parser.add_argument(
        "--no-restart",
        action="store_true",
        help="When --auto-lifecycle is used, do not relaunch Steam afterwards",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Scan games and print report without modifying Steam files",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging")
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {APP_VERSION}")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    if is_windows():
        try:
            sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
            sys.stderr.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
        except Exception:
            pass

    parser = build_parser()
    args = parser.parse_args(argv)
    setup_logging(verbose=args.verbose, log_to_file=True)

    folders = list(args.folders) if args.folders else get_default_game_folders(existing_only=True)
    options = SyncOptions(
        game_folders=folders,
        steam_path=args.steam_path,
        steam_user_id=args.user_id,
        download_artwork=not args.no_art,
        backup_shortcuts=not args.no_backup,
        dry_run=args.dry_run,
        steamgriddb_key=args.sgdb_key,
        auto_steam_lifecycle=args.auto_lifecycle,
        restart_steam=not args.no_restart,
        include_launchers=not args.no_launchers,
    )

    report = run_synchronization(options)

    print(f"=== {APP_NAME} v{APP_VERSION} Report ===")
    print(f"Status:       {'SUCCESS' if report.success else 'FAILED'}")
    print(f"Steam Dir:    {report.steam_path}")
    print(f"User ID:      {report.user_id}")
    print(f"Shortcuts:    {report.shortcuts_path}")
    print(f"Games Found:  {len(report.games_found)}")
    for game in report.games_found:
        size_mb = game.exe_size / (1024 * 1024)
        print(f"  - {game.clean_name} [{game.source}] -> {game.exe_name} ({size_mb:.1f} MB)")
    if not args.dry_run:
        print(f"Games Added:  {report.games_added}")
        print(f"Art Staged:   {report.art_downloaded}")
        print(f"Verification: {report.verification}")
    print(f"Message:      {report.message}")

    return 0 if report.success else 1


if __name__ == "__main__":
    sys.exit(main())

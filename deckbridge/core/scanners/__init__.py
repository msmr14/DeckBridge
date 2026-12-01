"""Cross-platform game scanners package."""

from deckbridge.core.scanners.epic import scan_epic_games
from deckbridge.core.scanners.gog import scan_gog_games
from deckbridge.core.scanners.heroic import scan_heroic_games
from deckbridge.core.scanners.lutris import scan_lutris_games
from deckbridge.core.scanners.standalone import scan_all_games, scan_standalone_games

__all__ = [
    "scan_all_games",
    "scan_epic_games",
    "scan_gog_games",
    "scan_heroic_games",
    "scan_lutris_games",
    "scan_standalone_games",
]

"""Module entrypoint: `python -m deckbridge` launches the GUI; `--cli` runs CLI."""

from __future__ import annotations

import sys


def main() -> int:
    if "--cli" in sys.argv[1:]:
        cli_args = [a for a in sys.argv[1:] if a != "--cli"]
        from deckbridge.cli import main as cli_main

        return cli_main(cli_args)

    from deckbridge.gui.app import main as gui_main

    return gui_main(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())

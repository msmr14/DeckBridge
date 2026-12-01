#!/usr/bin/env python3
"""CLI entrypoint shim for DeckBridge (delegates to deckbridge.cli)."""

from __future__ import annotations

import sys

from deckbridge.cli import main

if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""GUI entrypoint shim for DeckBridge (delegates to deckbridge.gui.app)."""

from __future__ import annotations

import sys

from deckbridge.gui.app import main

if __name__ == "__main__":
    sys.exit(main())

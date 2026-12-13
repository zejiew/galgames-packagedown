"""Unified entry point for GalUnpacker (CLI / Web Studio / Native Desktop GUI)."""

from __future__ import annotations

import sys

from galunpacker.cli.app import app

if __name__ == "__main__":
    # If launched with no arguments, default to starting the Web Studio GUI
    if len(sys.argv) == 1:
        sys.argv.append("web")
    app()

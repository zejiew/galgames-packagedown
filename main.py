"""Unified entry point for GalUnpacker (CLI / Web Studio / Native Desktop GUI)."""

from __future__ import annotations

import sys

from galunpacker.cli.app import app

if __name__ == "__main__":
    # When double-clicked as a frozen Windows .exe, launch the Native Desktop GUI;
    # from source with no args, default to Web Studio.
    if len(sys.argv) == 1:
        if getattr(sys, "frozen", False):
            sys.argv.append("gui")
        else:
            sys.argv.append("web")
    app()

"""Centralized logging configuration for GalUnpacker."""

from __future__ import annotations

import logging

LOGGER_NAME = "galunpacker"


def get_logger(name: str = LOGGER_NAME) -> logging.Logger:
    """Return a child logger under the `galunpacker` namespace."""
    if name == LOGGER_NAME or name.startswith(f"{LOGGER_NAME}."):
        return logging.getLogger(name)
    return logging.getLogger(f"{LOGGER_NAME}.{name}")


def configure_cli_logging(verbose: bool = False) -> None:
    """Configure stderr logging for CLI runs without breaking `--json` stdout output."""
    root_logger = logging.getLogger(LOGGER_NAME)
    level = logging.DEBUG if verbose else logging.WARNING
    root_logger.setLevel(level)
    if not any(getattr(h, "_galunpacker_cli", False) for h in root_logger.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("[%(levelname)s] %(name)s: %(message)s"))
        setattr(handler, "_galunpacker_cli", True)
        root_logger.addHandler(handler)
    for h in root_logger.handlers:
        if getattr(h, "_galunpacker_cli", False):
            h.setLevel(level)

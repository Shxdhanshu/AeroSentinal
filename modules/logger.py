"""Shared logging setup so every module logs in the same format."""
from __future__ import annotations

import logging

import config

_FORMAT = "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s"


def get_logger(name: str) -> logging.Logger:
    """Return a named logger; configures the root logger once."""
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(level=config.LOG_LEVEL, format=_FORMAT)
    return logging.getLogger(name)

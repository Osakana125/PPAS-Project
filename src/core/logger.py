"""
Centralised logging configuration for PPAS.

Usage::

    from src.core.logger import get_logger
    logger = get_logger(__name__)
    logger.info("hello")
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

_LOG_DIR = Path(__file__).resolve().parents[2] / "data" / "logs"
_LOG_DIR.mkdir(parents=True, exist_ok=True)

_FMT = "%(asctime)s [%(levelname)-8s] %(name)s - %(message)s"
_DATE_FMT = "%Y-%m-%d %H:%M:%S"

_configured = False


def _configure() -> None:
    """Set up root logger with a console handler and a rotating file handler."""
    global _configured
    if _configured:
        return

    root = logging.getLogger()
    root.setLevel(logging.DEBUG)

    # Console – INFO and above
    console = logging.StreamHandler(sys.stdout)
    console.setLevel(logging.INFO)
    console.setFormatter(logging.Formatter(_FMT, _DATE_FMT))

    # File – DEBUG and above (full trace for post-mortem)
    try:
        from logging.handlers import RotatingFileHandler

        file_handler = RotatingFileHandler(
            _LOG_DIR / "ppas.log",
            maxBytes=5 * 1024 * 1024,  # 5 MB
            backupCount=3,
            encoding="utf-8",
        )
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(logging.Formatter(_FMT, _DATE_FMT))
        root.addHandler(file_handler)
    except Exception:
        pass  # If file logging fails, console-only is acceptable

    root.addHandler(console)

    # Silence noisy third-party loggers
    for noisy in ("asyncio", "httpx", "httpcore", "uvicorn.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    _configured = True


def get_logger(name: str) -> logging.Logger:
    """Return a named logger, initialising the root logger on first call.

    Args:
        name: Typically ``__name__`` of the calling module.

    Returns:
        A :class:`logging.Logger` instance.
    """
    _configure()
    return logging.getLogger(name)

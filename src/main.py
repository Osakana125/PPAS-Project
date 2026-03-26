"""
PPAS – Persistent Point Automation Server
==========================================
Entry point.  Starts two concurrent async workloads:

1. **APScheduler** (AsyncIOScheduler) – fires registered task coroutines
   on their cron schedules.
2. **FastAPI / Uvicorn** – receives 2FA codes from the user via HTTP.

Both share the same :mod:`asyncio` event loop so tasks can ``await``
the ``twofa_manager.wait_for_code()`` future without blocking the server.

Run
---
Inside Docker::

    python src/main.py

Locally (for development)::

    cd PPAS-Project
    cp .env.example .env   # fill in your values
    python src/main.py
"""
from __future__ import annotations

import asyncio
import signal
import sys
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from src.api_server import start_api_server
from src.core.config import settings
from src.core.logger import get_logger
from src.services.db_manager import DBManager
from src.services.notifier import Notifier
from src.tasks.daily_report import DailyReportTask
from src.tasks.rakuten import RakutenLuckyKujiTask

logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Shared service singletons (created once, passed into every task)
# ---------------------------------------------------------------------------

def _build_services() -> tuple[DBManager, Notifier]:
    db = DBManager(settings.db_path)
    notifier = Notifier(settings.discord_webhook_url)
    return db, notifier


# ---------------------------------------------------------------------------
# Job registration
# ---------------------------------------------------------------------------

def _register_jobs(scheduler: AsyncIOScheduler, db: DBManager, notifier: Notifier) -> None:
    """Add all scheduled jobs to *scheduler*.

    Add site-specific tasks here as they are implemented.
    All times are in JST (Asia/Tokyo) to match the target sites.

    Args:
        scheduler: The :class:`AsyncIOScheduler` to register jobs on.
        db:        Shared database manager passed to each task.
        notifier:  Shared Discord notifier passed to each task.
    """
    # Rakuten Lucky Kuji – 08:00 JST (resets daily at midnight JST)
    rakuten_task = RakutenLuckyKujiTask(db=db, notifier=notifier)
    scheduler.add_job(
        rakuten_task.run,
        trigger=CronTrigger(hour=8, minute=0, timezone="Asia/Tokyo"),
        id="rakuten_lucky_kuji",
        name="Rakuten Lucky Kuji",
        replace_existing=True,
        misfire_grace_time=600,   # allow up to 10min late start
    )

    # Daily summary – 23:55 JST
    daily_report = DailyReportTask(db=db, notifier=notifier)
    scheduler.add_job(
        daily_report.run,
        trigger=CronTrigger(hour=23, minute=55, timezone="Asia/Tokyo"),
        id="daily_report",
        name="Daily Point Summary",
        replace_existing=True,
        misfire_grace_time=300,   # allow up to 5min late start
    )

    logger.info("Registered %d scheduled job(s).", len(scheduler.get_jobs()))


# ---------------------------------------------------------------------------
# Graceful shutdown
# ---------------------------------------------------------------------------

def _install_signal_handlers(
    scheduler: AsyncIOScheduler,
    notifier: Notifier,
    loop: asyncio.AbstractEventLoop,
) -> None:
    """Register SIGINT / SIGTERM handlers for clean shutdown.

    Args:
        scheduler: Scheduler to stop on signal.
        notifier:  Notifier whose HTTP client should be closed.
        loop:      The running event loop.
    """
    def _handle(sig: Any) -> None:
        logger.info("Received signal %s – initiating shutdown…", sig)
        loop.create_task(_shutdown(scheduler, notifier))

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _handle, sig)
        except (NotImplementedError, RuntimeError):
            # Windows does not support loop.add_signal_handler
            pass


async def _shutdown(scheduler: AsyncIOScheduler, notifier: Notifier) -> None:
    """Stop the scheduler and close shared resources."""
    scheduler.shutdown(wait=False)
    await notifier.close()
    logger.info("PPAS shutdown complete.")

    # Cancel remaining tasks so the event loop exits cleanly
    tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

async def main() -> None:
    """Initialise services, start the scheduler, and run the API server."""
    logger.info("PPAS starting up…")

    db, notifier = _build_services()

    scheduler = AsyncIOScheduler(timezone="Asia/Tokyo")
    _register_jobs(scheduler, db, notifier)
    scheduler.start()
    logger.info("Scheduler started.")

    loop = asyncio.get_running_loop()
    _install_signal_handlers(scheduler, notifier, loop)

    await notifier.send_text("🚀 PPAS が起動しました。")

    # Run the FastAPI server – this coroutine blocks until the server stops
    await start_api_server()

    # Reached only after server shutdown
    await _shutdown(scheduler, notifier)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)

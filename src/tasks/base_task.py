"""
Abstract base class for all PPAS automation tasks.

Subclass contract
-----------------
Override :meth:`execute_task` with the site-specific Playwright logic.
Return the number of points earned (0 if none / unknown).
Call :meth:`run` from the scheduler – it handles everything else:

* Opens a :class:`~src.core.browser_manager.BrowserManager` context
* Calls :meth:`execute_task` inside that context
* Persists the result to SQLite via :class:`~src.services.db_manager.DBManager`
* Reports success / failure to Discord via :class:`~src.services.notifier.Notifier`
* Saves the browser session on success

Example::

    class MyTask(BaseTask):
        async def execute_task(self, page: Page) -> int:
            await page.goto("https://example.com")
            ...
            return 10  # points earned
"""
from __future__ import annotations

import asyncio
import traceback
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Optional

from playwright.async_api import Page

from src.core.browser_manager import BrowserManager
from src.core.logger import get_logger
from src.services.db_manager import DBManager
from src.services.notifier import COLOR_ERROR, COLOR_SUCCESS, EmbedField, Notifier

logger = get_logger(__name__)


class BaseTask(ABC):
    """Template-method base for browser automation tasks.

    Args:
        site_key:  Short identifier used for session files and DB records
                   (e.g. ``"rakuten"``).
        task_name: Human-readable task label (e.g. ``"lucky_kuji"``).
        db:        Shared :class:`~src.services.db_manager.DBManager` instance.
        notifier:  Shared :class:`~src.services.notifier.Notifier` instance.
        jitter_s:  Maximum random jitter in seconds added before execution.
                   Helps avoid predictable bot-like timing patterns.
    """

    def __init__(
        self,
        site_key: str,
        task_name: str,
        db: DBManager,
        notifier: Notifier,
        jitter_s: float = 30.0,
    ) -> None:
        self.site_key = site_key
        self.task_name = task_name
        self._db = db
        self._notifier = notifier
        self._jitter_s = jitter_s

    # ------------------------------------------------------------------
    # Subclass contract
    # ------------------------------------------------------------------

    @abstractmethod
    async def execute_task(self, page: Page) -> int:
        """Perform the site-specific automation and return points earned.

        This method is called inside an active :class:`BrowserManager` context.
        The ``page`` argument is a fresh Playwright page with stealth applied
        and the saved session (cookies / localStorage) already loaded.

        Args:
            page: An open :class:`~playwright.async_api.Page` with the
                  site session restored.

        Returns:
            Number of points earned during this execution.
            Return ``0`` if no points were earned or the amount is unknown.

        Raises:
            Any exception here is caught by :meth:`run` and recorded as a
            ``"failure"`` in the database with a Discord error notification.
        """
        ...

    # ------------------------------------------------------------------
    # Template method (called by the scheduler)
    # ------------------------------------------------------------------

    async def run(self) -> None:
        """Execute the full task lifecycle.

        Steps:
        1. Apply random jitter delay.
        2. Open a :class:`BrowserManager` context and a new page.
        3. Call :meth:`execute_task`.
        4. On success: save session, record to DB, notify Discord.
        5. On failure: record to DB, notify Discord with error detail.
        """
        await self._jitter()

        started_at = datetime.utcnow()
        run_id: Optional[int] = None

        # Insert an in-progress record so crashes are still logged
        run_id = self._db.record_run(
            task_name=self.task_name,
            site=self.site_key,
            status="failure",       # will be updated on success
            points_earned=0,
            started_at=started_at,
        )

        try:
            async with BrowserManager(self.site_key) as bm:
                page = await bm.new_page()
                points = await self.execute_task(page)
                await bm.save_session()

            finished_at = datetime.utcnow()
            self._db.update_run(
                run_id,
                status="success",
                points_earned=points,
                finished_at=finished_at,
            )
            await self._notify_success(points, started_at, finished_at)
            logger.info(
                "Task '%s' succeeded: %d pts (%.1fs)",
                self.task_name,
                points,
                (finished_at - started_at).total_seconds(),
            )

        except asyncio.CancelledError:
            # Propagate cancellation cleanly
            self._db.update_run(run_id, status="skipped", finished_at=datetime.utcnow())
            logger.warning("Task '%s' was cancelled.", self.task_name)
            raise

        except Exception as exc:
            finished_at = datetime.utcnow()
            error_msg = f"{type(exc).__name__}: {exc}"
            tb = traceback.format_exc()

            self._db.update_run(
                run_id,
                status="failure",
                finished_at=finished_at,
                error_message=error_msg,
            )
            await self._notify_failure(exc, tb, started_at, finished_at)
            logger.error("Task '%s' failed: %s\n%s", self.task_name, error_msg, tb)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _jitter(self) -> None:
        """Sleep for a random duration up to ``_jitter_s`` seconds."""
        if self._jitter_s > 0:
            import random
            delay = random.uniform(0, self._jitter_s)
            logger.debug("Task '%s' jitter: sleeping %.1fs", self.task_name, delay)
            await asyncio.sleep(delay)

    async def _notify_success(
        self, points: int, started_at: datetime, finished_at: datetime
    ) -> None:
        elapsed = (finished_at - started_at).total_seconds()
        await self._notifier.send_embed(
            title=f"✅ {self.task_name} 完了",
            color=COLOR_SUCCESS,
            fields=[
                EmbedField("サイト", self.site_key, inline=True),
                EmbedField("獲得ポイント", f"{points:,} pt", inline=True),
                EmbedField("所要時間", f"{elapsed:.1f}s", inline=True),
            ],
            footer=f"完了時刻: {finished_at.strftime('%Y-%m-%d %H:%M:%S')} UTC",
        )

    async def _notify_failure(
        self,
        exc: Exception,
        tb: str,
        started_at: datetime,
        finished_at: datetime,
    ) -> None:
        elapsed = (finished_at - started_at).total_seconds()
        # Truncate traceback to fit within Discord embed limits
        tb_snippet = tb[-1800:] if len(tb) > 1800 else tb
        await self._notifier.send_embed(
            title=f"❌ {self.task_name} 失敗",
            description=f"```\n{tb_snippet}\n```",
            color=COLOR_ERROR,
            fields=[
                EmbedField("サイト", self.site_key, inline=True),
                EmbedField("所要時間", f"{elapsed:.1f}s", inline=True),
            ],
            footer=f"失敗時刻: {finished_at.strftime('%Y-%m-%d %H:%M:%S')} UTC",
        )

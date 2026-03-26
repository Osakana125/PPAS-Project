"""
Playwright browser management with stealth and session persistence.

Typical usage::

    async with BrowserManager("rakuten") as bm:
        page = await bm.new_page()
        await page.goto("https://www.rakuten.co.jp/")
        ...
        await bm.save_session()  # persist cookies / localStorage
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from playwright.async_api import (
    Browser,
    BrowserContext,
    Page,
    Playwright,
    async_playwright,
)

from src.core.config import settings
from src.core.logger import get_logger

logger = get_logger(__name__)


class BrowserManager:
    """Async context manager that owns a Playwright browser context.

    Args:
        site_key: Short identifier used to name the session file
                  (e.g. ``"rakuten"`` → ``data/sessions/rakuten.json``).

    Attributes:
        context: The active :class:`BrowserContext` (set after ``__aenter__``).
    """

    def __init__(self, site_key: str) -> None:
        self._site_key = site_key
        self._session_path: Path = settings.sessions_dir / f"{site_key}.json"

        self._playwright: Optional[Playwright] = None
        self._browser: Optional[Browser] = None
        self.context: Optional[BrowserContext] = None

    # ------------------------------------------------------------------
    # Context manager protocol
    # ------------------------------------------------------------------

    async def __aenter__(self) -> "BrowserManager":
        await self._start()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        await self._stop()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def _start(self) -> None:
        """Launch Playwright, open Chromium, and restore the saved session."""
        self._playwright = await async_playwright().start()

        launch_args = [
            "--no-sandbox",
            "--disable-setuid-sandbox",
            "--disable-blink-features=AutomationControlled",
        ]

        self._browser = await self._playwright.chromium.launch(
            headless=settings.headless,
            args=launch_args,
        )

        storage_state = self._load_session()

        context_opts: dict = {
            "viewport": {"width": 1280, "height": 800},
            "user_agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ),
            "locale": "ja-JP",
            "timezone_id": "Asia/Tokyo",
        }
        if storage_state:
            context_opts["storage_state"] = storage_state

        self.context = await self._browser.new_context(**context_opts)
        self.context.set_default_timeout(settings.browser_timeout_ms)

        await self._apply_stealth(self.context)

        logger.info("Browser started for site='%s' headless=%s", self._site_key, settings.headless)

    async def _stop(self) -> None:
        """Close the browser context and Playwright."""
        try:
            if self.context:
                await self.context.close()
            if self._browser:
                await self._browser.close()
            if self._playwright:
                await self._playwright.stop()
        except Exception as exc:
            logger.warning("Error during browser shutdown: %s", exc)
        finally:
            self.context = None
            self._browser = None
            self._playwright = None
        logger.info("Browser closed for site='%s'", self._site_key)

    # ------------------------------------------------------------------
    # Page helpers
    # ------------------------------------------------------------------

    async def new_page(self) -> Page:
        """Open and return a new page in the managed context.

        Returns:
            A ready-to-use :class:`Page`.

        Raises:
            RuntimeError: If called outside of the context manager.
        """
        if self.context is None:
            raise RuntimeError("BrowserManager is not started. Use 'async with BrowserManager(...)'.")
        page = await self.context.new_page()
        logger.debug("New page opened for site='%s'", self._site_key)
        return page

    # ------------------------------------------------------------------
    # Session persistence
    # ------------------------------------------------------------------

    async def save_session(self) -> None:
        """Persist the current browser cookies and localStorage to disk.

        The session is saved to ``data/sessions/<site_key>.json`` and can
        be restored on the next run to skip re-authentication.

        Raises:
            RuntimeError: If called outside of the context manager.
        """
        if self.context is None:
            raise RuntimeError("BrowserManager is not started.")

        storage_state = await self.context.storage_state()
        self._session_path.write_text(
            json.dumps(storage_state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        logger.info("Session saved to '%s'", self._session_path)

    def _load_session(self) -> Optional[dict]:
        """Load a previously saved session from disk.

        Returns:
            The parsed storage-state dict, or ``None`` if no session exists.
        """
        if not self._session_path.exists():
            logger.debug("No saved session found for site='%s'", self._site_key)
            return None

        try:
            data = json.loads(self._session_path.read_text(encoding="utf-8"))
            logger.info("Session loaded from '%s'", self._session_path)
            return data
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning("Failed to load session for site='%s': %s", self._site_key, exc)
            return None

    def clear_session(self) -> None:
        """Delete the stored session file (forces re-login on next run).

        Safe to call even if no session exists.
        """
        if self._session_path.exists():
            self._session_path.unlink()
            logger.info("Session cleared for site='%s'", self._site_key)

    # ------------------------------------------------------------------
    # Stealth
    # ------------------------------------------------------------------

    @staticmethod
    async def _apply_stealth(context: BrowserContext) -> None:
        """Inject stealth scripts into every page of *context*.

        Uses ``playwright-stealth`` when available; falls back to a minimal
        manual patch so the system stays functional even if the package is
        absent.

        Args:
            context: The browser context to harden.
        """
        try:
            from playwright_stealth import stealth_async  # type: ignore

            # Register the stealth hook for every new page
            async def _on_page(page: Page) -> None:
                await stealth_async(page)

            context.on("page", lambda p: context._loop.create_task(_on_page(p)))  # type: ignore[attr-defined]
            logger.debug("playwright-stealth registered")
        except ImportError:
            logger.warning(
                "playwright-stealth not installed – falling back to minimal navigator patch"
            )
            await context.add_init_script(
                """
                Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
                Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3] });
                Object.defineProperty(navigator, 'languages', { get: () => ['ja-JP', 'ja', 'en-US'] });
                window.chrome = { runtime: {} };
                """
            )

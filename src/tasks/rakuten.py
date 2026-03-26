"""
Rakuten automation tasks.

Implemented tasks
-----------------
RakutenLuckyKujiTask
    Plays the Rakuten "Lucky Kuji" (ラッキーくじ) daily lottery and returns
    the number of points awarded.

Login flow
----------
1. Navigate to the Rakuten login page.
2. Fill in email and password from ``settings``.
3. On SMS / app 2FA challenge: screenshot the prompt, post it to Discord,
   then ``await twofa_manager.wait_for_code()`` until the user submits the
   code via ``POST /2fa/submit``.
4. Submit the code and wait for redirect to the authenticated top page.

The browser session (cookies + localStorage) is persisted by
:class:`~src.tasks.base_task.BaseTask` on every successful run, so login
is only required when the session expires.
"""
from __future__ import annotations

import re
from typing import Optional

from playwright.async_api import Page, TimeoutError as PlaywrightTimeout

from src.api_server import twofa_manager
from src.core.config import settings
from src.core.logger import get_logger
from src.services.db_manager import DBManager
from src.services.notifier import Notifier
from src.tasks.base_task import BaseTask

logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# URLs  (may need updating if Rakuten restructures their site)
# ---------------------------------------------------------------------------
_LOGIN_URL = "https://grp01.id.rakuten.co.jp/rms/nid/login"
_KUJI_URL = "https://event.rakuten.co.jp/campaign/point-lucky/"
_TOP_URL = "https://www.rakuten.co.jp/"

# CSS / text selectors  (verified against Rakuten's DOM as of 2024-Q4;
# update if the page layout changes)
_SEL_EMAIL = 'input[name="u"]'
_SEL_PASSWORD = 'input[name="p"]'
_SEL_LOGIN_BTN = 'input[name="submit_btn"]'
_SEL_2FA_INPUT = 'input[name="otp"]'
_SEL_2FA_SUBMIT = 'input[type="submit"]'
_SEL_KUJI_BTN = "a.rnav-fukubukuro-btn, button.entry-btn, a[href*='kuji']"
_SEL_RESULT_POINTS = ".point-result, .kuji-result-point, [class*='result'] [class*='point']"
_SEL_ALREADY_PLAYED = ".already-played, .kuji-done, [class*='played']"
_SEL_LOGGED_IN = "#header_myrakuten, .myrakuten-link, [data-testid='header-mypage']"


class RakutenLuckyKujiTask(BaseTask):
    """Play the Rakuten Lucky Kuji daily lottery.

    Inherits the full run lifecycle (jitter, DB recording, Discord report)
    from :class:`~src.tasks.base_task.BaseTask`.

    Args:
        db:       Shared :class:`~src.services.db_manager.DBManager`.
        notifier: Shared :class:`~src.services.notifier.Notifier`.
    """

    def __init__(self, db: DBManager, notifier: Notifier) -> None:
        super().__init__(
            site_key="rakuten",
            task_name="lucky_kuji",
            db=db,
            notifier=notifier,
            jitter_s=60.0,   # up to 1 min random delay before hitting the site
        )

    # ------------------------------------------------------------------
    # BaseTask contract
    # ------------------------------------------------------------------

    async def execute_task(self, page: Page) -> int:
        """Run the full Lucky Kuji flow and return points earned.

        Args:
            page: Playwright page with the saved Rakuten session pre-loaded.

        Returns:
            Points awarded by the kuji, or ``0`` if already played today /
            the amount could not be parsed.
        """
        # Step 1 – ensure we are logged in
        await self._ensure_login(page)

        # Step 2 – play the kuji
        points = await self._play_kuji(page)

        return points

    # ------------------------------------------------------------------
    # Login
    # ------------------------------------------------------------------

    async def _ensure_login(self, page: Page) -> None:
        """Navigate to Rakuten top and log in if the session is expired.

        If no saved session exists (or the session cookie is expired) the
        full login flow is executed, including 2FA if required.

        Args:
            page: Active Playwright page.
        """
        logger.debug("Checking Rakuten session…")
        await page.goto(_TOP_URL, wait_until="domcontentloaded")

        if await self._is_logged_in(page):
            logger.info("Rakuten session is valid – skipping login.")
            return

        logger.info("Session expired or absent – logging in.")
        await self._login(page)

    async def _is_logged_in(self, page: Page) -> bool:
        """Return ``True`` if the current page shows the authenticated header.

        Args:
            page: The page to inspect.
        """
        try:
            await page.wait_for_selector(_SEL_LOGGED_IN, timeout=5_000)
            return True
        except PlaywrightTimeout:
            return False

    async def _login(self, page: Page) -> None:
        """Perform Rakuten login with optional 2FA.

        Args:
            page: Active Playwright page (will be navigated to the login URL).

        Raises:
            RuntimeError: If login credentials are not configured.
            asyncio.TimeoutError: If 2FA code is not submitted within 5 minutes.
        """
        if not settings.rakuten_email or not settings.rakuten_password:
            raise RuntimeError(
                "RAKUTEN_EMAIL / RAKUTEN_PASSWORD are not set in the environment."
            )

        await page.goto(_LOGIN_URL, wait_until="domcontentloaded")

        # Fill credentials
        await page.fill(_SEL_EMAIL, settings.rakuten_email)
        await page.fill(_SEL_PASSWORD, settings.rakuten_password)
        await page.click(_SEL_LOGIN_BTN)
        await page.wait_for_load_state("domcontentloaded")

        # Detect 2FA challenge
        if await self._is_2fa_page(page):
            await self._handle_2fa(page)

        if not await self._is_logged_in(page):
            raise RuntimeError("Login failed – check credentials or 2FA handling.")

        logger.info("Rakuten login succeeded.")

    async def _is_2fa_page(self, page: Page) -> bool:
        """Return ``True`` if the current page is a 2FA/OTP prompt.

        Args:
            page: The page to inspect.
        """
        try:
            await page.wait_for_selector(_SEL_2FA_INPUT, timeout=3_000)
            return True
        except PlaywrightTimeout:
            return False

    async def _handle_2fa(self, page: Page) -> None:
        """Screenshot the 2FA page, notify Discord, and wait for the code.

        Args:
            page: The 2FA challenge page.

        Raises:
            asyncio.TimeoutError: Propagated from :meth:`TwoFAManager.wait_for_code`
                                  if no code is received within 5 minutes.
        """
        logger.info("2FA challenge detected for site='rakuten'.")

        # Capture and send the prompt as an image so the user can read it
        screenshot: bytes = await page.screenshot(full_page=False)
        await self._notifier.send_image(
            screenshot,
            filename="rakuten_2fa.png",
            message=(
                "🔐 **楽天 2FA 認証が必要です**\n"
                f"`POST /2fa/submit` に `{{\"code\": \"<OTP>\"}}` を送信してください。\n"
                f"（タイムアウト: 5分）"
            ),
        )

        # Block until the user posts the code via the API
        code = await twofa_manager.wait_for_code("rakuten", timeout=300.0)

        await page.fill(_SEL_2FA_INPUT, code)
        await page.click(_SEL_2FA_SUBMIT)
        await page.wait_for_load_state("domcontentloaded")
        logger.info("2FA code submitted for site='rakuten'.")

    # ------------------------------------------------------------------
    # Lucky Kuji
    # ------------------------------------------------------------------

    async def _play_kuji(self, page: Page) -> int:
        """Navigate to the Lucky Kuji page and draw once.

        Args:
            page: Authenticated Playwright page.

        Returns:
            Points extracted from the result screen, or ``0``.
        """
        logger.info("Navigating to Lucky Kuji page.")
        await page.goto(_KUJI_URL, wait_until="domcontentloaded")

        # Already played today?
        if await self._already_played(page):
            logger.info("Lucky Kuji already played today – skipping.")
            return 0

        # Click the draw button
        try:
            await page.wait_for_selector(_SEL_KUJI_BTN, timeout=10_000)
            await page.click(_SEL_KUJI_BTN)
            await page.wait_for_load_state("domcontentloaded")
        except PlaywrightTimeout:
            logger.warning("Kuji draw button not found – page layout may have changed.")
            await self._send_debug_screenshot(page, "kuji_btn_not_found.png")
            return 0

        # Extract points from the result
        points = await self._parse_result_points(page)
        logger.info("Lucky Kuji result: %d pt", points)
        return points

    async def _already_played(self, page: Page) -> bool:
        """Return ``True`` if today's kuji has already been drawn.

        Args:
            page: The kuji page.
        """
        try:
            await page.wait_for_selector(_SEL_ALREADY_PLAYED, timeout=3_000)
            return True
        except PlaywrightTimeout:
            return False

    async def _parse_result_points(self, page: Page) -> int:
        """Extract the numeric point value from the kuji result screen.

        Args:
            page: The result page after clicking the draw button.

        Returns:
            Parsed integer point value, or ``0`` if not found / not parseable.
        """
        try:
            el = await page.wait_for_selector(_SEL_RESULT_POINTS, timeout=8_000)
            text: Optional[str] = await el.text_content()
            if text:
                # Extract the first integer from strings like "10ポイント当たり！"
                match = re.search(r"(\d[\d,]*)", text)
                if match:
                    return int(match.group(1).replace(",", ""))
        except PlaywrightTimeout:
            logger.warning("Result points element not found – returning 0.")
            await self._send_debug_screenshot(page, "kuji_result_unknown.png")
        return 0

    # ------------------------------------------------------------------
    # Debug helpers
    # ------------------------------------------------------------------

    async def _send_debug_screenshot(self, page: Page, filename: str) -> None:
        """Capture a screenshot and post it to Discord for debugging.

        Args:
            page:     The current page to screenshot.
            filename: Filename to display in Discord.
        """
        try:
            shot: bytes = await page.screenshot(full_page=True)
            await self._notifier.send_image(
                shot,
                filename=filename,
                message=f"⚠️ `{self.task_name}` デバッグスクリーンショット: `{filename}`",
            )
        except Exception as exc:
            logger.warning("Failed to send debug screenshot: %s", exc)

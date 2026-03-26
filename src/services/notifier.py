"""
Discord notification service for PPAS.

Three notification modes
------------------------
text      Simple text message via ``content`` field.
image     Multipart upload with an attached file (used to send 2FA screenshots).
embed     Rich Embed for daily/task summary reports.

All methods are async and share a single :class:`httpx.AsyncClient` session.

Usage::

    from src.services.notifier import Notifier
    from src.core.config import settings

    notifier = Notifier(settings.discord_webhook_url)

    await notifier.send_text("Task started")
    await notifier.send_image(image_bytes, filename="2fa.png", message="2FA required")
    await notifier.send_embed(title="Daily Report", fields=[...], color=0x00FF00)
    await notifier.close()
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import List, Optional, Tuple

import httpx

from src.core.logger import get_logger

logger = get_logger(__name__)

# Discord embed color constants
COLOR_INFO = 0x3498DB     # blue
COLOR_SUCCESS = 0x2ECC71  # green
COLOR_WARNING = 0xF39C12  # orange
COLOR_ERROR = 0xE74C3C    # red


class EmbedField:
    """Helper to build a Discord embed field dict.

    Args:
        name:   Field heading (max 256 chars).
        value:  Field body (max 1024 chars).
        inline: Whether to display side-by-side with adjacent fields.
    """

    def __init__(self, name: str, value: str, inline: bool = False) -> None:
        self.name = name
        self.value = value
        self.inline = inline

    def to_dict(self) -> dict:
        return {"name": self.name, "value": self.value, "inline": self.inline}


class Notifier:
    """Async Discord Webhook client.

    Args:
        webhook_url: Full Discord webhook URL.
        timeout:     HTTP request timeout in seconds.
    """

    def __init__(self, webhook_url: str, timeout: float = 10.0) -> None:
        self._webhook_url = webhook_url
        self._client = httpx.AsyncClient(timeout=timeout)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def send_text(self, message: str) -> None:
        """Send a plain text message to the webhook channel.

        Args:
            message: Text to post (max 2000 chars per Discord limits).
        """
        payload = {"content": message[:2000]}
        await self._post_json(payload)
        logger.debug("Discord text sent: %s", message[:80])

    async def send_image(
        self,
        image_data: bytes,
        *,
        filename: str = "screenshot.png",
        message: str = "",
    ) -> None:
        """Upload an image file to Discord (e.g. a 2FA QR/OTP screenshot).

        Args:
            image_data: Raw bytes of the image (PNG or JPEG).
            filename:   Filename shown in Discord (used to infer type).
            message:    Optional caption text posted alongside the image.
        """
        files: dict = {
            "file": (filename, image_data, _mime_type(filename)),
        }
        data: dict = {}
        if message:
            data["content"] = message[:2000]

        await self._post_multipart(files=files, data=data)
        logger.debug("Discord image sent: filename=%s", filename)

    async def send_embed(
        self,
        *,
        title: str,
        description: str = "",
        fields: Optional[List[EmbedField]] = None,
        color: int = COLOR_INFO,
        footer: str = "",
    ) -> None:
        """Send a rich Embed message.

        Suitable for daily summaries, task reports, and error digests.

        Args:
            title:       Embed title (max 256 chars).
            description: Embed body text (max 4096 chars).
            fields:      Up to 25 :class:`EmbedField` entries.
            color:       Left-border color as an integer (e.g. ``0x2ECC71``).
            footer:      Small footer text at the bottom of the embed.
        """
        embed: dict = {
            "title": title[:256],
            "description": description[:4096],
            "color": color,
        }
        if fields:
            embed["fields"] = [f.to_dict() for f in fields[:25]]
        if footer:
            embed["footer"] = {"text": footer[:2048]}

        payload = {"embeds": [embed]}
        await self._post_json(payload)
        logger.debug("Discord embed sent: title=%s", title)

    async def send_error(self, title: str, error: Exception) -> None:
        """Convenience wrapper to notify an unhandled exception.

        Args:
            title: Short description of what failed.
            error: The caught exception.
        """
        await self.send_embed(
            title=f"ERROR: {title}",
            description=f"```\n{type(error).__name__}: {error}\n```",
            color=COLOR_ERROR,
        )

    async def close(self) -> None:
        """Close the underlying HTTP client.  Call once on shutdown."""
        await self._client.aclose()
        logger.debug("Notifier HTTP client closed")

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _post_json(self, payload: dict, *, retries: int = 2) -> None:
        """POST JSON payload, retrying on 5xx or network errors."""
        for attempt in range(1, retries + 2):
            try:
                resp = await self._client.post(self._webhook_url, json=payload)
                if resp.status_code in (200, 204):
                    return
                if resp.status_code == 429:
                    # Rate-limited: honour retry_after
                    retry_after = float(resp.json().get("retry_after", 1))
                    logger.warning("Discord rate-limited, retrying after %.1fs", retry_after)
                    await asyncio.sleep(retry_after)
                    continue
                logger.error("Discord webhook error %d: %s", resp.status_code, resp.text[:200])
                return
            except httpx.HTTPError as exc:
                logger.warning("Discord HTTP error (attempt %d): %s", attempt, exc)
                if attempt <= retries:
                    await asyncio.sleep(2 ** attempt)

    async def _post_multipart(
        self,
        *,
        files: dict,
        data: dict,
        retries: int = 2,
    ) -> None:
        """POST multipart/form-data (for image uploads)."""
        for attempt in range(1, retries + 2):
            try:
                resp = await self._client.post(
                    self._webhook_url, files=files, data=data
                )
                if resp.status_code in (200, 204):
                    return
                logger.error(
                    "Discord multipart error %d: %s", resp.status_code, resp.text[:200]
                )
                return
            except httpx.HTTPError as exc:
                logger.warning("Discord multipart error (attempt %d): %s", attempt, exc)
                if attempt <= retries:
                    await asyncio.sleep(2 ** attempt)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _mime_type(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    return {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg"}.get(
        ext.lstrip("."), "application/octet-stream"
    )

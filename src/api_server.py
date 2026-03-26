"""
2FA Webhook receiver for PPAS.

Flow
----
1. A Playwright task hits a 2FA wall and calls ``await twofa_manager.wait_for_code()``.
2. The task screenshots the OTP prompt and posts it to Discord via :mod:`notifier`.
3. The user reads the OTP, then POSTs it to ``POST /2fa/submit``.
4. The FastAPI handler stores the code and fires the ``asyncio.Event``.
5. ``wait_for_code()`` unblocks and returns the code to the task.

The server shares the same asyncio event-loop as the scheduler / tasks because
it is started with ``asyncio.create_task`` (see ``main.py``).

Security
--------
All mutating endpoints require ``Authorization: Bearer <API_SECRET_TOKEN>``.
``GET /health`` is public for uptime monitoring.
"""
from __future__ import annotations

import asyncio
from typing import Optional

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from src.core.config import settings
from src.core.logger import get_logger

logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# 2FA state manager
# ---------------------------------------------------------------------------

class TwoFAManager:
    """Coordinates 2FA code hand-off between the API and Playwright tasks.

    Only one 2FA challenge is handled at a time.  If a second challenge
    arrives while one is in progress the new ``wait_for_code`` call will
    clear the previous state automatically.
    """

    def __init__(self) -> None:
        self._event: asyncio.Event = asyncio.Event()
        self._code: Optional[str] = None
        self._site: Optional[str] = None

    async def wait_for_code(self, site: str, timeout: float = 300.0) -> str:
        """Block until a code is submitted via the API, then return it.

        Args:
            site:    Human-readable name of the site awaiting 2FA
                     (stored for logging / Discord prompts).
            timeout: Seconds to wait before raising :exc:`asyncio.TimeoutError`.

        Returns:
            The OTP / verification code submitted by the user.

        Raises:
            asyncio.TimeoutError: If no code is received within *timeout* seconds.
        """
        # Reset any previous challenge
        self._event.clear()
        self._code = None
        self._site = site
        logger.info("2FA wait started for site='%s' (timeout=%.0fs)", site, timeout)

        await asyncio.wait_for(self._event.wait(), timeout=timeout)

        code = self._code
        self._code = None
        self._site = None
        logger.info("2FA code received for site='%s'", site)
        return code  # type: ignore[return-value]

    def submit_code(self, code: str) -> None:
        """Store *code* and unblock any waiting task.

        Called by the FastAPI endpoint handler.

        Args:
            code: The OTP or verification code entered by the user.

        Raises:
            RuntimeError: If no task is currently waiting for a code.
        """
        if not self._event or self._event.is_set():
            raise RuntimeError("No task is currently waiting for a 2FA code.")
        self._code = code
        self._event.set()
        logger.info("2FA code submitted for site='%s'", self._site)

    @property
    def is_waiting(self) -> bool:
        """``True`` if a task is currently waiting for a 2FA code."""
        return bool(self._site and not self._event.is_set())

    @property
    def waiting_site(self) -> Optional[str]:
        """The site currently waiting for 2FA, or ``None``."""
        return self._site if self.is_waiting else None


# Module-level singleton imported by tasks and the API router
twofa_manager = TwoFAManager()


# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------

app = FastAPI(
    title="PPAS 2FA API",
    description="Internal webhook receiver for 2-factor authentication codes.",
    version="1.0.0",
    docs_url="/docs",
    redoc_url=None,
)

_bearer = HTTPBearer()


def _require_auth(
    credentials: HTTPAuthorizationCredentials = Depends(_bearer),
) -> None:
    """Dependency that validates the Bearer token against ``API_SECRET_TOKEN``."""
    if credentials.credentials != settings.api_secret_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing API token.",
        )


# ---------------------------------------------------------------------------
# Request / response schemas
# ---------------------------------------------------------------------------

class SubmitCodeRequest(BaseModel):
    """Body for ``POST /2fa/submit``."""

    code: str
    """The OTP or SMS verification code (4–8 digits typical)."""


class StatusResponse(BaseModel):
    """Body for ``GET /2fa/status``."""

    is_waiting: bool
    waiting_site: Optional[str] = None


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@app.get("/health", tags=["meta"])
async def health() -> dict:
    """Liveness probe – no auth required.

    Returns:
        ``{"status": "ok"}``
    """
    return {"status": "ok"}


@app.get(
    "/2fa/status",
    response_model=StatusResponse,
    tags=["2fa"],
    dependencies=[Depends(_require_auth)],
)
async def get_2fa_status() -> StatusResponse:
    """Check whether a task is currently waiting for a 2FA code.

    Returns:
        :class:`StatusResponse` with ``is_waiting`` and ``waiting_site``.
    """
    return StatusResponse(
        is_waiting=twofa_manager.is_waiting,
        waiting_site=twofa_manager.waiting_site,
    )


@app.post(
    "/2fa/submit",
    status_code=status.HTTP_200_OK,
    tags=["2fa"],
    dependencies=[Depends(_require_auth)],
)
async def submit_2fa_code(body: SubmitCodeRequest) -> dict:
    """Submit a 2FA code to unblock the waiting Playwright task.

    Args (JSON body):
        code: The OTP / SMS code to hand off.

    Returns:
        ``{"message": "Code accepted"}`` on success.

    Raises:
        422: If the request body is malformed.
        409: If no task is currently waiting for a code.
        401: If the Bearer token is missing or incorrect.
    """
    if not twofa_manager.is_waiting:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="No task is currently waiting for a 2FA code.",
        )
    try:
        twofa_manager.submit_code(body.code)
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))

    return {"message": "Code accepted"}


# ---------------------------------------------------------------------------
# Server bootstrap (called from main.py via asyncio.create_task)
# ---------------------------------------------------------------------------

async def start_api_server() -> None:
    """Start the Uvicorn server inside the running event-loop.

    Designed to be launched with ``asyncio.create_task(start_api_server())``
    so it shares the same loop as the scheduler and Playwright tasks.
    """
    config = uvicorn.Config(
        app=app,
        host=settings.api_host,
        port=settings.api_port,
        loop="none",          # re-use the existing event loop
        log_level="warning",  # suppress uvicorn's own access logs (we have ours)
    )
    server = uvicorn.Server(config)
    logger.info(
        "2FA API server starting on %s:%d", settings.api_host, settings.api_port
    )
    await server.serve()

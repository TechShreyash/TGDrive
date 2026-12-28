"""Run the Main Bot: connect it, follow saved settings and report its status."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from tgdrive.telegram.connection_errors import (
    TelegramConnectionError,
    connection_problem,
)

if TYPE_CHECKING:
    from tgdrive.telegram.bot_mode import BotMode

logger = logging.getLogger(__name__)

PERMISSIONS_HELP = (
    "Make this bot an administrator of the storage channel with Post Messages "
    "and Delete Messages enabled."
)
_NO_BOT = "Set up the Main Bot in Connections, then retry."
_OFF = "Turn on the Main Bot in Connections, then retry."
_EMPTY: dict[str, str | None] = {
    "state": "not_configured",
    "error": None,
    "display_name": None,
    "username": None,
}
_STATES = {
    "TELEGRAM_CREDENTIALS_REVOKED": (
        "credentials_revoked",
        "Telegram no longer accepts this bot's token. Get a new one from BotFather "
        "and save it here.",
    ),
    "TELEGRAM_CHANNEL_ACCESS": ("missing_permissions", PERMISSIONS_HELP),
    "CHANNEL_RIGHTS": ("missing_permissions", PERMISSIONS_HELP),
    "TELEGRAM_RECONNECTING": (
        "reconnecting",
        "Telegram cannot be reached. TGDrive reconnects automatically.",
    ),
}


def bot_id(token: str) -> str:
    return token.split(":", 1)[0]


def main_bot_status(runtime: Any, settings: Any) -> dict[str, str | None]:
    """What Connections and Bot imports show; never the token."""
    main_bot = getattr(runtime, "main_bot", None)
    if main_bot is not None:
        return main_bot.status()
    return _EMPTY | {"state": _idle_state(settings) or "unavailable"}


def _idle_state(settings: Any) -> str | None:
    """Why no Main Bot should be running, or None when one should."""
    if not settings.main_bot_token_value:
        return "not_configured"
    return None if settings.managed_main_bot_enabled else "off"


def _problem(error: Exception) -> TelegramConnectionError:
    return connection_problem(error, "bot") or TelegramConnectionError(
        "Telegram cannot be reached.", "TELEGRAM_RECONNECTING"
    )


class MainBot:
    """Owns ``runtime.bot_mode``; the runtime retries whatever fails to start."""

    def __init__(self, runtime: Any, create: Callable[[], BotMode | None]) -> None:
        self.runtime = runtime
        self._create = create
        self._problem: TelegramConnectionError | None = None
        self._skip_missed = False
        self._lock = asyncio.Lock()
        self._applied = self._configuration()

    def _configuration(self) -> tuple[int, str, str | None]:
        settings = self.runtime.settings
        return (
            settings.api_id,
            settings.api_hash.get_secret_value(),
            None if _idle_state(settings) else settings.main_bot_token_value,
        )

    def detach(self) -> None:
        """Without a bot, imports wait for one instead of a retry nobody runs."""
        transfers = self.runtime.transfers
        if transfers is not None:
            settings = self.runtime.settings
            transfers._bot_intake = None

            def refusal(record: Any) -> str | None:
                if record.context.get("kind") == "upload":
                    return None  # Received already; uploading needs no Main Bot.
                return _OFF if _idle_state(settings) == "off" else _NO_BOT

            transfers.registry.bot_access.refusal = refusal
            transfers.registry.refresh_bot_retries()

    @property
    def pending_imports(self) -> int:
        """Imports that only the running bot can finish."""
        return getattr(self.runtime.bot_mode, "active_imports", 0)

    async def retire(self) -> None:
        """Cancel this bot's imports and remove its copies while it is connected."""
        async with self._lock:
            mode = self.runtime.bot_mode
            if mode is None:
                return
            try:
                await mode.retire()
            except Exception:
                logger.exception("Could not settle every import of the previous bot")

    async def start(self) -> None:
        """Connect the configured bot. Connections shows why when this raises."""
        async with self._lock:
            await self._start()

    def prepare(self) -> BotMode | None:
        """Create the configured bot without connecting it yet."""
        if self.runtime.bot_mode is None:
            self._applied = self._configuration()
            self.runtime.bot_mode = self._create()
        return self.runtime.bot_mode

    async def _start(self) -> None:
        mode = self.prepare()
        if mode is None:
            return
        try:
            if self._skip_missed:
                await mode.client.skip_missed_messages()
                self._skip_missed = False
            await mode.start()
        except Exception as error:
            self._problem = _problem(error)
            raise
        self._problem = None

    async def apply(self) -> None:
        """Follow the saved token without a restart; a failed start is retried."""
        async with self._lock:
            before, now = self._applied, self._configuration()
            mode = self.runtime.bot_mode
            if now == before and not (
                mode is not None
                and (self._connection_lost(mode) or mode.access_problem)
            ):
                return
            self._applied, self._problem = now, None
            token = now[2]
            same_bot = bool(token and before[2] and bot_id(token) == bot_id(before[2]))
            if not same_bot:
                # Files sent while this bot was off stay out of the drive.
                self._skip_missed = True
            try:
                if mode is not None:
                    if token and same_bot and now[:2] == before[:2]:
                        # Pending imports belong to this bot, so it keeps running.
                        await mode.renew_token(token)
                        if mode.started:
                            await self._verify(mode)
                    else:
                        await self._stop(mode)
                if self.runtime.telegram_ready:
                    await self._start()
            except Exception as error:
                self._problem = _problem(error)
                logger.warning(
                    "Main Bot could not start (%s); retrying automatically",
                    type(error).__name__,
                )
                self.runtime.retry_connections(now=True)

    @staticmethod
    def _connection_lost(mode: BotMode) -> bool:
        """Whether the client gave up reconnecting, so only a new sign-in helps."""
        error = mode.client.connection_error
        return (
            mode.started and error is not None and error.code != "TELEGRAM_RECONNECTING"
        )

    @staticmethod
    async def _verify(mode: BotMode) -> None:
        try:
            await mode.verify_access()
        except Exception as error:
            # The bot keeps the reason and refuses new files until it is fixed.
            logger.warning("Main Bot check failed (%s)", type(error).__name__)

    async def _stop(self, mode: BotMode) -> None:
        self.runtime.bot_mode = None
        self.detach()
        try:
            await mode.stop()
        except Exception:
            logger.exception("Failed to stop the previous Main Bot")

    async def check(self) -> None:
        """Recheck permissions for Refresh, and start a fixed bot right away."""
        async with self._lock:
            mode = self.runtime.bot_mode
            if mode is None or not mode.started:
                self.runtime.retry_connections(now=True)
                return
            token = self.runtime.settings.main_bot_token_value
            if token and self._connection_lost(mode):
                try:
                    await mode.renew_token(token)
                except Exception as error:
                    self._problem = _problem(error)
                    self.runtime.retry_connections(now=True)
                    return
            await self._verify(mode)

    def status(self) -> dict[str, str | None]:
        result = dict(_EMPTY)
        idle = _idle_state(self.runtime.settings)
        if idle is not None:
            return result | {"state": idle}
        mode = self.runtime.bot_mode
        client = mode.client if mode is not None else None
        problem = self._problem
        started = mode is not None and mode.started
        if mode is not None and mode.started:
            problem = mode.client.connection_error or mode.access_problem
        for name in ("display_name", "username"):
            result[name] = getattr(client, name, None)
        if problem is not None:
            state, text = _STATES.get(problem.code, ("unavailable", str(problem)))
            return result | {"state": state, "error": text}
        if started and client is not None and client.is_connected:
            return result | {"state": "connected"}
        return result | {
            "state": "reconnecting",
            "error": None
            if self.runtime.telegram_ready
            else "The Main Bot starts once TGDrive has verified the storage channel.",
        }

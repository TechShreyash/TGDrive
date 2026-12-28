"""Owner-only connection management with isolated verification and restart apply."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
from typing import Any, Literal, Protocol, cast

from pydantic import Field, SecretStr, ValidationError
from telethon import TelegramClient, types
from telethon.sessions import StringSession

from tgdrive.core.concurrency import journalled
from tgdrive.core.config import Settings
from tgdrive.observability.log_descriptions import SystemOperation
from tgdrive.observability.owner_logs import OwnerLogs
from tgdrive.settings.managed_settings import (
    ManagedClient,
    ManagedDocument,
    ManagedMainBot,
    PrivateModel,
    SettingsProblem,
    apply_document,
    connection_key,
    initial_clients,
    read_document,
    save_document,
)
from tgdrive.telegram.channel_state import (
    fetch_channel_state,
    storage_bot_rights_problem,
    storage_channel_problem,
)
from tgdrive.telegram.client_identity import IdentityCache, account_identity
from tgdrive.telegram.client_pool import ClientStatus
from tgdrive.telegram.connection_errors import connection_problem
from tgdrive.telegram.main_bot import PERMISSIONS_HELP, bot_id, main_bot_status

logger = logging.getLogger(__name__)
_PREFLIGHT_LOG = logging.getLogger("tgdrive.private_telegram_preflight")
_PREFLIGHT_LOG.addHandler(logging.NullHandler())
_PREFLIGHT_LOG.propagate = False
_PREFLIGHT_LOG.setLevel(logging.CRITICAL + 1)


class ClientChange(PrivateModel):
    id: str | None = Field(default=None, max_length=80)
    label: str = Field(min_length=1, max_length=80)
    kind: Literal["bot", "user"]
    enabled: bool = True
    credential: SecretStr | None = None


class MainBotChange(PrivateModel):
    """Omitted fields stay as they are."""

    credential: SecretStr | None = None
    enabled: bool | None = None
    # How many pending imports the owner agreed to cancel.
    cancel_imports: int = Field(default=0, ge=0)


class ConnectionVerifier(Protocol):
    def __call__(
        self,
        api_id: int,
        api_hash: str,
        row: ManagedClient,
        channel: int,
        /,
        *,
        identity_cache: IdentityCache | None = None,
        require_pin: bool = True,
    ) -> Awaitable[str]: ...


class SettingsChange(PrivateModel):
    expected_revision: int = Field(ge=0)
    api_id: int | None = Field(default=None, gt=0, le=2147483647)
    api_hash: SecretStr | None = None
    clients: list[ClientChange] | None = Field(default=None, min_length=1)
    main_bot: MainBotChange | None = None


async def verify_connection(
    api_id: int,
    api_hash: str,
    row: ManagedClient,
    channel: int,
    *,
    identity_cache: IdentityCache | None = None,
    require_pin: bool = True,
) -> str:
    """No messages are sent: use a separate in-memory session for every probe."""
    client = None
    try:
        session = (
            StringSession(row.credential.get_secret_value())
            if row.kind == "user"
            else StringSession()
        )
        client = TelegramClient(
            session,
            api_id,
            api_hash,
            receive_updates=False,
            flood_sleep_threshold=0,
            request_retries=2,
            connection_retries=0,
            timeout=10,
            auto_reconnect=False,
            base_logger=_PREFLIGHT_LOG,
        )
        client.parse_mode = ""
        async with asyncio.timeout(25):
            await client.connect()
            if row.kind == "bot":
                await client.sign_in(bot_token=row.credential.get_secret_value())
            elif not await client.is_user_authorized():
                raise SettingsProblem(
                    "Premium session has expired or is not authorized"
                )
            account = cast(types.User | None, await client.get_me())
            if account is None or bool(account.bot) != (row.kind == "bot"):
                raise SettingsProblem(
                    "Telegram account does not match the connection type"
                )
            if row.kind == "bot" and account.id != int(
                row.credential.get_secret_value().split(":", 1)[0]
            ):
                raise SettingsProblem("Telegram bot identity did not match its token")
            if row.kind == "user" and not getattr(account, "premium", False):
                raise SettingsProblem(
                    "This account does not have an active Telegram Premium subscription"
                )
            try:
                chat, full_chat = await fetch_channel_state(client, channel)
            except ValueError:
                chat = full_chat = None  # Telethon cannot find a channel not joined.
            if chat is None or not getattr(chat, "broadcast", False):
                raise SettingsProblem(
                    "The account cannot access the configured storage channel",
                    code="CHANNEL_RIGHTS",
                )
            problem = storage_channel_problem(chat, full_chat)
            if problem is not None:
                raise SettingsProblem(problem[1], code=problem[0])
            if (
                storage_bot_rights_problem(
                    chat,
                    require_pin=require_pin,
                    required_rights=None if row.kind == "bot" else ("post_messages",),
                )
                is not None
            ):
                raise SettingsProblem(
                    "Storage bots need the required channel administrator permissions; "
                    "Premium accounts need permission to post.",
                    code="CHANNEL_RIGHTS",
                )
            runtime_name = (
                f"storage-bot-{account.id}"
                if row.kind == "bot"
                else f"premium-user-{account.id}"
            )
            if identity_cache is not None:
                with suppress(Exception):
                    identity = account_identity(account)
                    if any(identity.values()):
                        await asyncio.to_thread(
                            identity_cache.write, runtime_name, identity
                        )
            return runtime_name
    except SettingsProblem:
        raise
    except Exception as error:
        access_problem = connection_problem(error, row.kind)
        delay = getattr(error, "seconds", None)
        if access_problem is not None:
            detail = str(access_problem)
        elif isinstance(delay, int) and delay > 0:
            detail = (
                "Telegram temporarily limited verification. Wait before trying again."
            )
        else:
            detail = (
                "Telegram could not verify this connection. Check credentials, "
                "account access, and network connectivity."
            )
        problem = SettingsProblem(detail, code="SETTINGS_PREFLIGHT_FAILED", status=503)
        problem.retry_after = delay if isinstance(delay, int) and delay > 0 else None
        problem.retryable = isinstance(
            error, (TimeoutError, ConnectionError, OSError)
        ) or type(error).__name__ in {
            "ServerError",
            "RpcCallFailError",
            "TimedOutError",
        }
        raise problem from None
    finally:
        if client is not None:
            with suppress(Exception):
                await cast(Awaitable[None], client.disconnect())


def _adds_only(document, existing, api_id, api_hash) -> bool:
    """True when a save only adds accounts or renames labels.

    Pending transfers keep their accounts, so this is safe while work runs.
    """
    if document.api_id != api_id or document.api_hash != api_hash:
        return False
    rows = document.clients
    return len(rows) >= len(existing) and all(
        row.id == prior.id
        and row.kind == prior.kind
        and row.enabled == prior.enabled
        and row.credential == prior.credential
        for row, prior in zip(rows, existing, strict=False)
    )


def _runtime_name(row: ManagedClient) -> str | None:
    if row.runtime_name is not None:
        return row.runtime_name
    if row.kind == "bot":
        return "storage-bot-" + row.credential.get_secret_value().split(":", 1)[0]
    return None


class ConnectionManager:
    def __init__(
        self,
        settings: Any,
        runtime: Any,
        *,
        verifier: ConnectionVerifier = verify_connection,
    ):
        self.settings = settings
        self.runtime = runtime
        self.verifier: ConnectionVerifier = verifier
        self.lock = asyncio.Lock()
        self.active = initial_clients(settings)
        self._saved_revision = self._applied_revision = settings.managed_revision
        self._applied_api = (settings.api_id, settings.api_hash)
        self.identity_cache = IdentityCache(settings.resolved_data_dir)
        self._checks: dict[str, dict[str, Any]] = {}
        self._checks_revision: int | None = None
        self._check_tasks: set[asyncio.Task] = set()
        self._main_bot_check: asyncio.Task | None = None
        self._refresh_not_before = 0.0

    def login_api(self) -> tuple[int, SecretStr, int]:
        """Private handoff for bounded login challenges; never an HTTP response."""
        # Adding an account never disturbs pending work, so only backup state counts.
        self._ensure_idle(include_work=False)
        revision, api_id, api_hash, _ = self._desired()
        return api_id, api_hash, revision

    def session_is_saved(self, session_string: str) -> bool | None:
        """Resolve ambiguous save outcomes without exposing the private session."""
        try:
            document = read_document(self.settings.resolved_data_dir)
            if document is None:
                return False
            return any(
                row.kind == "user"
                and secrets.compare_digest(
                    row.credential.get_secret_value().encode(), session_string.encode()
                )
                for row in document.clients
            )
        except Exception:
            # Never revoke an authorization that may already be persisted.
            return None

    def _ensure_idle(self, *, include_work: bool = True) -> None:
        if include_work:
            self._ensure_no_work()
        self._ensure_backup_confirmed()

    def _ensure_no_work(self) -> None:
        runtime = self.runtime
        if getattr(getattr(runtime, "bot_mode", None), "active_imports", 0):
            raise SettingsProblem(
                "Wait for the bot import to finish before changing connections.",
                code="SETTINGS_BUSY",
                status=409,
            )
        registry = getattr(runtime, "registry", None) or getattr(
            getattr(runtime, "transfers", None), "registry", None
        )
        records = registry.list() if registry is not None else ()
        if any(
            str(record.committed.status) not in {"completed", "cancelled"}
            for record in records
        ):
            raise SettingsProblem(
                "Finish or cancel pending transfers before changing connections.",
                code="SETTINGS_BUSY",
                status=409,
            )
        finished = {record.id for record in records}
        receipts = runtime.mongo.db.receipts.find(
            {"data.state": {"$in": ["receiving", "queued", "cancelling"]}}
        )
        if any(
            row["data"]["total_size"] and row["_id"] not in finished for row in receipts
        ):
            raise SettingsProblem(
                "Finish or cancel browser uploads before changing connections.",
                code="SETTINGS_BUSY",
                status=409,
            )

    def _ensure_backup_confirmed(self) -> None:
        runtime = self.runtime
        backup = getattr(runtime, "backup", None)
        store = getattr(runtime, "store", None)
        protection_status: Callable[..., dict[str, Any]] | None = getattr(
            backup, "protection_status", None
        )
        if store is not None and callable(protection_status):
            status = protection_status(store)
            clean_watermark = (
                status.get("protected_revision") == store.revision
                and status.get("metadata_revision") == store.revision
            )
            if status.get("recovery_required") or (
                status.get("state") != "protected" and not clean_watermark
            ):
                raise SettingsProblem(
                    "Wait for the current drive backup to be confirmed before "
                    "changing connections.",
                    code="SETTINGS_BUSY",
                    status=409,
                )

    def _desired(self) -> tuple[int, int, SecretStr, list[ManagedClient]]:
        document = read_document(self.settings.resolved_data_dir)
        if document is not None:
            return (
                document.revision,
                document.api_id,
                document.api_hash,
                document.clients,
            )
        return (
            0,
            self.settings.api_id,
            self.settings.api_hash,
            [row.model_copy() for row in self.active],
        )

    async def _pool_status_by_id(
        self,
        rows: list[ManagedClient],
        api_id: int,
        api_hash: SecretStr,
    ) -> dict[str, ClientStatus | None]:
        pool = getattr(self.runtime, "pool", None)
        read_status: Callable[[], Awaitable[Sequence[ClientStatus]]] | None = getattr(
            pool, "status", None
        )
        statuses = await read_status() if callable(read_status) else ()
        by_key = {}
        by_name = {}
        for status in statuses:
            key = getattr(status, "configuration_key", None)
            if key is None:
                # Injected providers may expose only an account name.
                by_name[status.name] = status
            else:
                by_key[key] = status
        return {
            row.id: by_key.get(
                connection_key(
                    row.kind, api_id, api_hash, row.credential.get_secret_value()
                )
            )
            or by_name.get(_runtime_name(row) or "")
            for row in rows
        }

    async def _active_snapshot(self) -> list[dict[str, Any]]:
        rows = self.active
        statuses = await self._pool_status_by_id(rows, *self._applied_api)
        result = []
        for row in rows:
            status = statuses[row.id]
            result.append(
                {
                    "id": row.id,
                    "label": row.label,
                    "display_name": getattr(status, "display_name", None),
                    "username": getattr(status, "username", None),
                    "identity_refreshing": bool(
                        getattr(status, "identity_refreshing", False)
                    ),
                    "kind": row.kind,
                    "identity_retry_at": getattr(status, "identity_retry_at", None),
                    "runtime_name": getattr(status, "name", None),
                    "connected": getattr(status, "connected", None),
                    "healthy": bool(getattr(status, "healthy", False)),
                    "premium": bool(
                        row.kind == "user" and getattr(status, "started", False)
                    ),
                    "active_leases": getattr(status, "active_leases", 0),
                    "error": getattr(status, "error", None)
                    or (
                        "Connection unavailable. Refresh to check credentials and "
                        "storage-channel access, then repair the connection."
                        if getattr(status, "last_error_type", None)
                        else None
                    ),
                    "error_code": getattr(status, "error_code", None),
                }
            )
        return result

    async def refresh_connections(
        self, *, owner_logs: OwnerLogs | None = None
    ) -> dict[str, Any]:
        """Check saved credentials in isolated sessions; never block startup."""
        async with self.lock:
            if not self._check_tasks and time.monotonic() >= self._refresh_not_before:
                revision, api_id, api_hash, rows = await asyncio.to_thread(
                    self._desired
                )
                self._checks_revision = revision
                self._checks = {
                    row.id: {"connection_check": "queued"}
                    for row in rows
                    if row.enabled
                }
                self._refresh_not_before = time.monotonic() + 30
                # Reconnect saved clients that failed to start; running ones stay.
                retry: Callable[[], Awaitable[None]] | None = getattr(
                    getattr(self.runtime, "pool", None), "retry_failed", None
                )
                if callable(retry) and revision == self._applied_revision:
                    await retry()
                main_bot = getattr(self.runtime, "main_bot", None)
                if main_bot is not None:
                    self._main_bot_check = asyncio.create_task(main_bot.check())
                    self._check_tasks.add(self._main_bot_check)
                    self._main_bot_check.add_done_callback(self._check_tasks.discard)
                gate = asyncio.Semaphore(2)
                for position, row in enumerate(rows, 1):
                    if not row.enabled:
                        continue
                    task = asyncio.create_task(
                        self._check_connection(
                            revision,
                            api_id,
                            api_hash,
                            row,
                            gate,
                            owner_logs,
                            connection_position=position,
                        )
                    )
                    self._check_tasks.add(task)
                    task.add_done_callback(self._check_tasks.discard)
        return await self.snapshot()

    async def _check_connection(
        self,
        revision,
        api_id,
        api_hash,
        row,
        gate,
        owner_logs: OwnerLogs | None,
        *,
        connection_position: int,
    ):
        state = self._checks[row.id]
        name = _runtime_name(row)

        def record_outcome(outcome: Literal["Completed", "Failed"]) -> None:
            if owner_logs is not None and self._checks.get(row.id) is state:
                owner_logs.record_system(
                    SystemOperation.CONNECTION_CHECK,
                    outcome,
                    connection_position=connection_position,
                )

        try:
            deadline = 0.0
            for attempt in range(3):
                while True:
                    if name:
                        with suppress(Exception):
                            deadline = max(
                                deadline,
                                await asyncio.to_thread(
                                    self.identity_cache.retry_at, name
                                ),
                            )
                        retry_at: Callable[[str], Awaitable[float]] | None = getattr(
                            getattr(self.runtime, "pool", None),
                            "account_retry_at",
                            None,
                        )
                        if callable(retry_at):
                            deadline = max(deadline, await retry_at(name))
                    if deadline <= time.time():
                        break
                    state.update(
                        connection_check="waiting", connection_retry_at=deadline
                    )
                    await asyncio.sleep(max(0, deadline - time.time()))
                async with gate:
                    current_revision, _, _, _ = await asyncio.to_thread(self._desired)
                    if current_revision != revision:
                        return
                    state.update(connection_check="checking", connection_retry_at=None)
                    try:
                        async with asyncio.timeout(30):
                            verified_name = await self.verifier(
                                api_id,
                                api_hash.get_secret_value(),
                                row,
                                self.settings.storage_channel,
                                identity_cache=self.identity_cache,
                                require_pin=False,
                            )
                        if name is not None and verified_name != name:
                            raise SettingsProblem(
                                "Telegram returned a different account. "
                                "Review the saved connection."
                            )
                        pool = getattr(self.runtime, "pool", None)
                        restore: Callable[..., Awaitable[None]] | None = getattr(
                            pool, "restore_channel_access", None
                        )
                        if (
                            callable(restore)
                            and revision
                            == self._saved_revision
                            == self._applied_revision
                        ):
                            await restore(
                                verified_name,
                                configuration_key=connection_key(
                                    row.kind,
                                    api_id,
                                    api_hash,
                                    row.credential.get_secret_value(),
                                ),
                            )
                        state.update(
                            connection_check="passed",
                            connection_check_error=None,
                            connection_checked_at=time.time(),
                        )
                        record_outcome("Completed")
                        return
                    except Exception as error:
                        # Only our sanitized verifier messages may reach the browser.
                        detail = (
                            str(error)
                            if isinstance(error, SettingsProblem)
                            else ("Could not check this connection. Try again.")
                        )
                        delay = getattr(error, "retry_after", None)
                        limited = isinstance(delay, int) and delay > 0
                        deadline = time.time() + (
                            delay + 0.25
                            if isinstance(delay, int) and delay > 0
                            else (5 if attempt == 0 else 15)
                        )
                        if limited and name:
                            with suppress(Exception):
                                await asyncio.to_thread(
                                    self.identity_cache.defer, name, deadline
                                )
                            defer: Callable[[str, float], Awaitable[None]] | None = (
                                getattr(
                                    getattr(self.runtime, "pool", None),
                                    "defer_client",
                                    None,
                                )
                            )
                            if callable(defer):
                                await defer(name, deadline)
                        if attempt == 2 or not (
                            limited
                            or getattr(error, "retryable", False)
                            or isinstance(
                                error, (TimeoutError, ConnectionError, OSError)
                            )
                        ):
                            state.update(
                                connection_check="failed",
                                connection_check_error=detail,
                                connection_checked_at=time.time(),
                                connection_retry_at=deadline if limited else None,
                            )
                            record_outcome("Failed")
                            return
                        state.update(
                            connection_check="waiting",
                            connection_retry_at=deadline,
                            connection_check_error=None,
                        )
        except asyncio.CancelledError:
            raise
        except Exception:
            state.update(
                connection_check="failed",
                connection_check_error="Could not check this connection. Try again.",
                connection_checked_at=time.time(),
                connection_retry_at=None,
            )
            record_outcome("Failed")

    async def close(self) -> None:
        tasks = list(self._check_tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._check_tasks.clear()

    async def snapshot(self) -> dict[str, Any]:
        while True:
            revision, api_id, _, rows = await asyncio.to_thread(self._desired)
            result = await self._capture_snapshot(revision, api_id, rows)
            # Discard health and rows sampled across a completed save or apply.
            if (
                revision >= self._saved_revision
                and result["applied_revision"] == self._applied_revision
            ):
                return result

    async def _capture_snapshot(
        self, revision: int, api_id: int, rows: list[ManagedClient]
    ) -> dict[str, Any]:
        applied_revision = self._applied_revision
        active = await self._active_snapshot()
        names = [row["runtime_name"] for row in active if row["runtime_name"]] + [
            name for row in rows if (name := _runtime_name(row)) is not None
        ]
        main_bot = main_bot_status(self.runtime, self.settings)
        token = self.settings.main_bot_token_value
        if token:
            names += [f"bot-mode-{bot_id(token)}", f"storage-bot-{bot_id(token)}"]
        cached_names = {}
        with suppress(Exception):
            cached_names = await asyncio.to_thread(self.identity_cache.read_many, names)
        result = await asyncio.to_thread(
            self._snapshot,
            revision,
            api_id,
            rows,
            applied_revision,
            active,
            cached_names,
        )
        document = await asyncio.to_thread(
            read_document, self.settings.resolved_data_dir
        )
        saved = document is not None and document.main_bot is not None
        view = self._main_bot_view(main_bot, token, rows, cached_names)
        return result | {"main_bot": view | {"saved": saved}}

    def _main_bot_view(self, status, token, rows, cached_names):
        view = dict(status)
        shared = None
        if token:
            identity = bot_id(token)
            if not (view["display_name"] or view["username"]):
                for prefix in ("storage-bot-", "bot-mode-"):
                    view |= cached_names.get(prefix + identity, {})
            shared = next(
                (
                    row.id
                    for row in rows
                    if row.kind == "bot"
                    and bot_id(row.credential.get_secret_value()) == identity
                ),
                None,
            )
        checking = self._main_bot_check is not None and not self._main_bot_check.done()
        return view | {
            "storage_client_id": shared,
            "checking": checking,
            "pending_imports": self._pending_bot_imports(),
        }

    def _snapshot(
        self,
        revision: int,
        api_id: int,
        rows: list[ManagedClient],
        applied_revision: int,
        active: list[dict[str, Any]],
        cached_names: dict[str, dict[str, str | None]],
    ) -> dict[str, Any]:
        active_by_id = {row["id"]: row for row in active}
        clients = []
        for row in rows:
            live = (
                active_by_id.get(row.id, {})
                if row.enabled and revision == applied_revision
                else {}
            )
            identity = {
                "display_name": live.get("display_name"),
                "username": live.get("username"),
            }
            identity_name = _runtime_name(row) or live.get("runtime_name")
            if identity_name is not None:
                identity = cached_names.get(identity_name, identity)
            clients.append(
                {
                    "id": row.id,
                    "label": row.label,
                    "kind": row.kind,
                    "enabled": row.enabled,
                    "configured": True,
                    "display_name": identity.get("display_name"),
                    "username": identity.get("username"),
                    "identity_refreshing": live.get("identity_refreshing", False),
                    "identity_retry_at": live.get("identity_retry_at"),
                    "connected": live.get("connected"),
                    "healthy": live.get("healthy", False),
                    "premium": live.get("premium", False),
                    "active_leases": live.get("active_leases", 0),
                    "error": live.get("error"),
                    "error_code": live.get("error_code"),
                    **(
                        self._checks.get(row.id, {})
                        if row.enabled and revision == self._checks_revision
                        else {}
                    ),
                }
            )
        backup = getattr(self.runtime, "backup", None)
        store = getattr(self.runtime, "store", None)
        protection_status: Callable[..., dict[str, Any]] | None = getattr(
            backup, "protection_status", None
        )
        return {
            "revision": revision,
            "applied_revision": applied_revision,
            "api_id": api_id,
            "api_hash_configured": True,
            "storage_channel": self.settings.storage_channel,
            "clients": clients,
            "active_clients": active,
            "storage_channel_error": getattr(
                self.runtime, "storage_channel_error", None
            ),
            "stats": self._stats(),
            "recovery": protection_status(store)
            if store is not None and callable(protection_status)
            else None,
        }

    def _stats(self) -> dict[str, Any]:
        store = getattr(self.runtime, "store", None)
        result: dict[str, Any] = {
            "files": 0,
            "folders": 0,
            "total_bytes": 0,
            "trashed_files": 0,
            "trashed_bytes": 0,
        }
        statistics: Callable[[], dict[str, Any]] | None = getattr(
            store, "statistics", None
        )
        if callable(statistics):
            result.update(statistics())
        registry = getattr(self.runtime, "registry", None) or getattr(
            getattr(self.runtime, "transfers", None), "registry", None
        )
        records = (
            [record.committed for record in registry.list()]
            if registry is not None
            else ()
        )
        counts = Counter(str(item.status) for item in records)
        result.update(
            active_jobs=counts["running"] + counts["cancelling"],
            queued_jobs=counts["queued"],
            failed_jobs=counts["error"],
        )
        return result

    def _share_token(
        self,
        change: SettingsChange,
        existing: list[ManagedClient],
        rows: list[ManagedClient],
    ) -> tuple[ManagedMainBot | None, list[ManagedClient]]:
        """Give the Main Bot and its Storage Bot one token when they are one bot.

        Returns the Main Bot to save, or None when this change leaves it alone.
        """
        current = self.settings.main_bot_token_value
        enabled = self.settings.managed_main_bot_enabled
        if change.main_bot is not None:
            requested = change.main_bot
            if requested.credential is None and current is None:
                raise SettingsProblem("Add a token for the Main Bot first.")
            try:
                main_bot = ManagedMainBot(
                    credential=requested.credential or SecretStr(current or ""),
                    enabled=enabled if requested.enabled is None else requested.enabled,
                )
            except ValidationError:
                raise SettingsProblem(
                    "Enter the complete bot token from BotFather."
                ) from None
            if requested.credential is None:
                return main_bot, rows
            token = main_bot.credential.get_secret_value()
            return main_bot, [
                row.model_copy(update={"credential": SecretStr(token)})
                if row.kind == "bot"
                and bot_id(row.credential.get_secret_value()) == bot_id(token)
                else row
                for row in rows
            ]
        prior = {row.id: row.credential for row in existing}
        for row in rows:
            token = row.credential.get_secret_value()
            if (
                current
                and row.kind == "bot"
                and row.credential != prior.get(row.id)
                and token != current
                and bot_id(token) == bot_id(current)
            ):
                return ManagedMainBot(credential=row.credential, enabled=enabled), rows
        return None, rows

    def _leaves_main_bot(self, main_bot: ManagedMainBot) -> bool:
        """Whether the bot serving now would stop, along with its imports."""
        current = self.settings.main_bot_token_value
        return bool(
            current
            and self.settings.managed_main_bot_enabled
            and not (
                main_bot.enabled
                and bot_id(main_bot.credential.get_secret_value()) == bot_id(current)
            )
        )

    def _ensure_main_bot_allowed(
        self, main_bot: ManagedMainBot, cancel_imports: int
    ) -> None:
        token = main_bot.credential.get_secret_value()
        replica = getattr(self.runtime, "replica", None)
        backup_token = replica.backup_bot_token() if replica is not None else None
        if main_bot.enabled and backup_token and bot_id(backup_token) == bot_id(token):
            raise SettingsProblem(
                "This is your Channel Backup bot. Use a different bot as the Main "
                "Bot, so that the backup stays independent.",
                code="REPLICA_SAME_BOT",
                status=409,
            )
        pending = self._pending_bot_imports()
        if self._leaves_main_bot(main_bot) and pending > cancel_imports:
            raise SettingsProblem(
                "Only the current bot can read the files it received. This would "
                f"cancel {pending} pending bot import{'' if pending == 1 else 's'}.",
                code="MAIN_BOT_IMPORTS_PENDING",
                status=409,
            )

    def _pending_bot_imports(self) -> int:
        return getattr(getattr(self.runtime, "main_bot", None), "pending_imports", 0)

    async def _verify_main_bot(self, document: ManagedDocument, token: str) -> str:
        try:
            return await self.verifier(
                document.api_id,
                document.api_hash.get_secret_value(),
                ManagedClient(
                    id="main-bot",
                    label="Main Bot",
                    kind="bot",
                    credential=SecretStr(token),
                ),
                self.settings.storage_channel,
                identity_cache=self.identity_cache,
                require_pin=False,
            )
        except SettingsProblem as problem:
            if problem.code != "CHANNEL_RIGHTS":
                raise
            raise SettingsProblem(PERMISSIONS_HELP, code="CHANNEL_RIGHTS") from None

    async def _credential_repair(
        self, document: ManagedDocument, existing: list[ManagedClient], api_id, api_hash
    ) -> dict[str, str] | None:
        """Allow credential-only repairs without discarding pending sender journals."""
        if (
            document.api_id != api_id
            or document.api_hash != api_hash
            or [row.id for row in document.clients] != [row.id for row in existing]
        ):
            return None
        statuses = await self._pool_status_by_id(existing, api_id, api_hash)
        changed = {}
        for row, prior in zip(document.clients, existing, strict=True):
            if row.kind != prior.kind or row.enabled != prior.enabled:
                return None
            if row.credential == prior.credential:
                continue
            name = _runtime_name(prior) or getattr(statuses[prior.id], "name", None)
            if not name or not name.startswith(("storage-bot-", "premium-user-")):
                return None
            changed[row.id] = name
        return changed or None

    async def save(self, change: SettingsChange) -> dict[str, Any]:
        async with self.lock:
            await self.close()
            self._checks.clear()
            self._refresh_not_before = 0
            revision, api_id, api_hash, existing = await asyncio.to_thread(
                self._desired
            )
            if change.expected_revision != revision:
                raise SettingsProblem(
                    "Connection settings changed. Refresh before saving.",
                    code="SETTINGS_CONFLICT",
                    status=409,
                )
            known = {row.id: row for row in existing}
            rows = existing
            if change.clients is not None:
                rows = []
                for requested in change.clients:
                    prior = known.get(requested.id) if requested.id else None
                    if requested.id is not None and prior is None:
                        raise SettingsProblem("Unknown connection identifier")
                    if prior is not None and prior.kind != requested.kind:
                        raise SettingsProblem("A connection type cannot be changed")
                    credential = requested.credential or (
                        prior.credential if prior else None
                    )
                    if credential is None:
                        raise SettingsProblem("New connections require a credential")
                    rows.append(
                        ManagedClient(
                            id=prior.id if prior else secrets.token_hex(16),
                            label=requested.label,
                            kind=requested.kind,
                            enabled=requested.enabled,
                            credential=credential,
                            runtime_name=prior.runtime_name
                            if prior and requested.credential is None
                            else None,
                        )
                    )
            main_bot, rows = self._share_token(change, existing, rows)
            cancel_imports = change.main_bot.cancel_imports if change.main_bot else 0
            saved = await asyncio.to_thread(
                read_document, self.settings.resolved_data_dir
            )
            try:
                document = ManagedDocument(
                    revision=revision + 1,
                    api_id=change.api_id if change.api_id is not None else api_id,
                    api_hash=change.api_hash
                    if change.api_hash is not None
                    else api_hash,
                    clients=rows,
                    main_bot=main_bot or (saved and saved.main_bot),
                )
            except ValidationError:
                raise SettingsProblem(
                    "Invalid connection settings. Check API credentials and keep "
                    "at least one enabled storage bot."
                ) from None
            document.private_bytes()  # Bound the file before any network work.
            # Validate the effective startup configuration before saving.
            effective = self.settings.model_dump(by_alias=True)
            effective.update(
                API_ID=document.api_id,
                API_HASH=document.api_hash,
                BOT_TOKENS=",".join(
                    row.credential.get_secret_value()
                    for row in rows
                    if row.kind == "bot" and row.enabled
                ),
                STRING_SESSIONS=",".join(
                    row.credential.get_secret_value()
                    for row in rows
                    if row.kind == "user" and row.enabled
                ),
            )
            if document.main_bot is not None:
                effective["MAIN_BOT_TOKEN"] = document.main_bot.credential
            try:
                Settings(_env_file=None, **effective)
            except ValidationError:
                raise SettingsProblem(
                    "These connections cannot satisfy the current configuration. "
                    "Check the configured storage credentials."
                ) from None
            if main_bot is not None:
                await asyncio.to_thread(
                    self._ensure_main_bot_allowed, main_bot, cancel_imports
                )
            repair = None
            addition = _adds_only(document, existing, api_id, api_hash)
            if main_bot is not None and (
                rows == existing
                and (document.api_id, document.api_hash) == (api_id, api_hash)
            ):
                repair = {}  # Storage clients keep working, so nothing has to wait.
            else:
                try:
                    await asyncio.to_thread(
                        self._ensure_idle, include_work=not addition
                    )
                except SettingsProblem:
                    repair = await self._credential_repair(
                        document, existing, api_id, api_hash
                    )
                    if repair is None:
                        raise
            # Verify replacements before saving; retain unchanged connections
            # during a same-account repair. Running clients are not replaced here.
            gate = asyncio.Semaphore(2)

            async def verify(row: ManagedClient) -> str | None:
                if not row.enabled:
                    return _runtime_name(row)
                if repair is not None and row.id not in repair:
                    return row.runtime_name
                async with gate:
                    return await self.verifier(
                        document.api_id,
                        document.api_hash.get_secret_value(),
                        row,
                        self.settings.storage_channel,
                        identity_cache=self.identity_cache,
                        require_pin=False,
                    )

            checks = [verify(row) for row in rows]
            # Turning a bot off must work even when Telegram refuses its token.
            if (
                main_bot is not None
                and (
                    main_bot.enabled
                    or (change.main_bot is None or change.main_bot.credential)
                )
                and not any(
                    row.enabled
                    and row.credential == main_bot.credential
                    and (repair is None or row.id in repair)
                    for row in rows
                )
            ):
                token = main_bot.credential.get_secret_value()
                checks.append(self._verify_main_bot(document, token))
            try:
                async with asyncio.timeout(90):
                    results = await asyncio.gather(*checks, return_exceptions=True)
                    for result in results:
                        if isinstance(result, asyncio.CancelledError):
                            raise result
                    names: list[str | None] = []
                    for result in results:
                        if isinstance(result, SettingsProblem):
                            raise result
                        if isinstance(result, BaseException):
                            if not isinstance(result, Exception):
                                raise result
                            raise SettingsProblem(
                                "Telegram verification failed. No changes were saved.",
                                code="SETTINGS_PREFLIGHT_FAILED",
                                status=503,
                            )
                        names.append(result)
                    del names[len(rows) :]
            except TimeoutError:
                raise SettingsProblem(
                    "Telegram verification timed out. No changes were saved.",
                    code="SETTINGS_PREFLIGHT_FAILED",
                    status=503,
                ) from None
            active_names = [
                name
                for row, name in zip(rows, names, strict=True)
                if row.enabled and name is not None
            ]
            if len(set(active_names)) != len(active_names):
                raise SettingsProblem("The same Telegram account cannot be added twice")
            for row, name in zip(rows, names, strict=True):
                if repair is not None and row.id in repair and name != repair[row.id]:
                    raise SettingsProblem(
                        "Pending transfers require the same Telegram account. "
                        "Replace the token or session for that account; changing "
                        "its identity requires finishing pending transfers first.",
                        code="SETTINGS_BUSY",
                        status=409,
                    )
                row.runtime_name = name
            if repair is None:
                await asyncio.to_thread(self._ensure_idle, include_work=not addition)
            if main_bot is not None:
                await asyncio.to_thread(
                    self._ensure_main_bot_allowed, main_bot, cancel_imports
                )

            async def commit_and_apply() -> None:
                live_bot = getattr(self.runtime, "main_bot", None)
                leaving = main_bot is not None and self._leaves_main_bot(main_bot)
                await asyncio.to_thread(
                    save_document, self.settings.resolved_data_dir, document, revision
                )
                self._saved_revision = document.revision
                if live_bot is not None and leaving:
                    # Its settings and connection stay until its imports are settled.
                    await live_bot.retire()
                try:
                    await self._apply(document)
                except Exception:
                    logger.exception("Saved connections could not be applied live")
                if live_bot is not None:
                    await live_bot.apply()

            await journalled(commit_and_apply)()
            return await self.snapshot()

    async def _apply(self, document: ManagedDocument) -> None:
        """Load saved connections into the running settings and client pool."""
        apply_document(self.settings, document)
        from tgdrive.telegram.clients import client_entries

        pool = getattr(self.runtime, "pool", None)
        reconfigure: Callable[..., Awaitable[None]] | None = getattr(
            pool, "reconfigure", None
        )
        active = [
            row
            for kind in ("bot", "user")
            for row in document.clients
            if row.kind == kind and row.enabled
        ]

        def publish_applied() -> None:
            self.active = active
            self._applied_api = (document.api_id, document.api_hash)
            self._applied_revision = document.revision

        if callable(reconfigure):
            await reconfigure(
                *client_entries(self.settings), on_publish=publish_applied
            )
        elif pool is None:
            publish_applied()

    async def add_authenticated_session(
        self, expected_revision: int, label: str, session_string: str
    ) -> dict[str, Any]:
        revision, _, _, existing = await asyncio.to_thread(self._desired)
        if revision != expected_revision:
            raise SettingsProblem(
                "Connection settings changed. Refresh before saving.",
                code="SETTINGS_CONFLICT",
                status=409,
            )
        clients = [
            ClientChange(id=row.id, label=row.label, kind=row.kind, enabled=row.enabled)
            for row in existing
        ]
        clients.append(
            ClientChange(label=label, kind="user", credential=SecretStr(session_string))
        )
        return await self.save(
            SettingsChange(expected_revision=revision, clients=clients)
        )


def get_connection_manager(settings, runtime) -> ConnectionManager:
    manager = getattr(runtime, "connection_manager", None)
    if manager is None:
        manager = ConnectionManager(settings, runtime)
        runtime.connection_manager = manager
    return manager

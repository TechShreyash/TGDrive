"""Owner-only optional replica controls, including recovery-only startup."""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import BinaryIO

from fastapi import Depends, HTTPException, Request, Response
from pydantic import Field, SecretStr, StrictBool

from tgdrive.core.concurrency import owned_worker
from tgdrive.observability.log_descriptions import SystemOperation
from tgdrive.observability.owner_logs_api import log_operation
from tgdrive.recovery.recovery_file import MAX_STAGED_RECOVERY_BYTES
from tgdrive.recovery.stopping import WorkStopped
from tgdrive.replication.replica_activation import (
    is_legacy_inline_candidate,
    legacy_recovery_record_error,
)
from tgdrive.settings.managed_settings import PrivateModel, SettingsProblem
from tgdrive.storage.capacity import (
    CapacityUnavailable,
    measure_capacity,
    probe_for_directory,
    require_headroom,
)


class ConfigureReplica(PrivateModel):
    channel_id: int = Field(lt=0)
    bot_token: SecretStr = Field(min_length=20, max_length=256)
    independent_accounts: StrictBool


class ReplicaAction(PrivateModel):
    action: str = Field(max_length=32)


class RecoverReplica(PrivateModel):
    source_channel: int | None = Field(default=None, lt=0)
    bot_token: SecretStr | None = Field(default=None, min_length=20, max_length=256)
    key: SecretStr | None = Field(default=None, min_length=64, max_length=64)
    message_id: int | None = Field(default=None, gt=0)
    target_channel: int | None = Field(default=None, lt=0)
    target_bot_token: SecretStr | None = Field(
        default=None, min_length=20, max_length=256
    )
    confirm_channel: str = Field(default="", max_length=32)
    activate: StrictBool = False
    catalog_only: StrictBool = False


def register_replica_routes(app, settings, require_admin, get_runtime):
    def service(request):
        runtime = get_runtime(request)
        if getattr(runtime, "replica", None) is None:
            from tgdrive.replication.replica import ChannelReplica

            runtime.replica = ChannelReplica(settings, runtime)
        return runtime.replica

    async def invoke(operation):
        try:
            return await operation
        except SettingsProblem:
            raise
        except WorkStopped:
            raise HTTPException(
                503, "TGDrive is stopping. Try again after the restart."
            ) from None
        except Exception as error:
            from tgdrive.replication.replica_transport import ReplicaTransportError

            detail = (
                str(error)
                if isinstance(error, (ReplicaTransportError, ValueError))
                else "Backup operation could not be verified. "
                "Review channel access and try again."
            )
            raise HTTPException(422, detail) from None

    admin = [Depends(require_admin)]

    @app.get("/api/v1/replica", dependencies=admin)
    async def status(request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        return await asyncio.to_thread(service(request).status)

    @app.post(
        "/api/v1/replica/configure",
        dependencies=[
            *admin,
            Depends(log_operation(SystemOperation.BACKUP_CONFIGURE), scope="function"),
        ],
    )
    async def configure(payload: ConfigureReplica, request: Request):
        current = service(request)
        if getattr(get_runtime(request), "store", None) is None:
            raise HTTPException(
                409, "Restore the existing catalog before configuring a new backup."
            )
        async with current.control:
            if current._operation.locked():
                raise HTTPException(
                    409, "Pause and wait for the current part to finish first."
                )
            async with current._operation:
                return await invoke(
                    current.configure(
                        payload.channel_id,
                        payload.bot_token.get_secret_value(),
                        payload.independent_accounts,
                    )
                )

    @app.post("/api/v1/replica/action", dependencies=admin)
    async def action(payload: ReplicaAction, request: Request):
        current = service(request)
        async with current.control:
            return await invoke(current.action(payload.action))

    @app.get("/api/v1/replica/file", dependencies=admin)
    async def backup_file(request: Request):
        current = service(request)
        from tgdrive.web.media_streaming import _LeasedStreamingResponse

        opened = []

        def open_download() -> tuple[Path, BinaryIO]:
            acquire: Callable[[], tuple[Path, BinaryIO]] | None = getattr(
                current, "open_recovery_file", None
            )
            if callable(acquire):
                path, content = acquire()
            else:
                path = current.recovery_file()
                content = path.open("rb")
            opened.append(content)
            return path, content

        try:
            _path, content = await owned_worker(open_download)
        except BaseException:
            for content in opened:
                content.close()
            raise

        async def release():
            content.close()

        async def body():
            while block := await owned_worker(content.read, 64 * 1024):
                yield block

        return _LeasedStreamingResponse(
            body(),
            release=release,
            authorize=lambda: require_admin(request),
            media_type="application/octet-stream",
            headers={
                "Content-Length": str(os.fstat(content.fileno()).st_size),
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Disposition": 'attachment; filename="tgdrive-backup.tgdb"',
            },
        )

    @app.post("/api/v1/replica/import", dependencies=admin)
    async def import_file(request: Request):
        if settings.demo_mode:
            raise HTTPException(403, "Backup restore is disabled in demo mode")
        if (
            request.headers.get("content-type", "").split(";", 1)[0]
            != "application/octet-stream"
        ):
            raise HTTPException(
                415, "Upload the recovery file as application/octet-stream"
            )
        source_values = request.headers.getlist("x-tgdrive-source-channel")
        token_values = request.headers.getlist("x-tgdrive-bot-token")
        key_values = request.headers.getlist("x-tgdrive-recovery-key")
        if max(len(source_values), len(token_values), len(key_values)) > 1:
            raise HTTPException(
                422, "Supply only one channel, bot token and recovery key"
            )
        source = None
        if source_values:
            if re.fullmatch(r"-[1-9][0-9]{0,18}", source_values[0]) is None:
                raise HTTPException(
                    422, "Enter the surviving channel's negative numeric ID"
                )
            source = int(source_values[0])
            if source < -(1 << 63):
                raise HTTPException(422, "The surviving channel ID is invalid")
        token = token_values[0] if token_values else None
        if (
            token is not None
            and re.fullmatch(r"[1-9][0-9]{4,14}:[A-Za-z0-9_-]{20,}", token) is None
        ):
            raise HTTPException(422, "Enter a valid replacement bot token")
        # Only a backup from TGDrive 2.0-2.2 has a key of its own.
        key = key_values[0] if key_values else None
        if key is not None and re.fullmatch(r"[0-9a-fA-F]{64}", key) is None:
            raise HTTPException(
                422, "A recovery key has exactly 64 hexadecimal characters"
            )
        current = service(request)
        async with current.control:
            if current._operation.locked() or await asyncio.to_thread(
                lambda: current.blocked
            ):
                raise HTTPException(
                    409,
                    "Pause or finish the existing recovery before opening another file",
                )
            async with current._operation:
                path = current.directory / (".replica-import-" + secrets.token_hex(16))
                try:
                    with path.open("xb", buffering=0) as target:
                        path.chmod(0o600)
                        size = 0
                        from tgdrive.web.file_bandwidth import PacedReceive

                        bandwidth = getattr(get_runtime(request), "bandwidth", None)
                        body_request = (
                            Request(
                                request.scope,
                                receive=PacedReceive(
                                    request.receive, bandwidth.download
                                ),
                            )
                            if bandwidth is not None
                            else request
                        )
                        async for part in body_request.stream():
                            size += len(part)
                            if size > MAX_STAGED_RECOVERY_BYTES:
                                raise HTTPException(
                                    413,
                                    "The encrypted recovery file exceeds "
                                    "its size limit",
                                )

                            outstanding_bytes = current._remaining_staging_bytes()

                            def write_part(
                                part=part, outstanding_bytes=outstanding_bytes
                            ):
                                require_headroom(
                                    measure_capacity(
                                        path.parent,
                                        probe_directory=probe_for_directory(
                                            settings, path.parent
                                        ),
                                    ),
                                    len(part),
                                    reserve_bytes=settings.min_free_bytes,
                                    outstanding_bytes=outstanding_bytes,
                                )
                                if target.write(part) != len(part):
                                    raise OSError("Incomplete recovery import write")

                            await owned_worker(write_part)
                    await require_admin(request)
                    return await invoke(
                        current.inspect_file(path, key or current.key(), source, token)
                    )
                except OSError as error:
                    raise HTTPException(
                        503 if isinstance(error, CapacityUnavailable) else 507,
                        "The recovery file could not be staged. Check backing-capacity "
                        "probe availability, free space and permissions.",
                    ) from None
                finally:
                    path.unlink(missing_ok=True)

    @app.get("/api/v1/replica/report", dependencies=admin)
    async def report(request: Request):
        return Response(
            json.dumps(
                await asyncio.to_thread(service(request).report_details),
                ensure_ascii=False,
            ),
            media_type="application/json",
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": (
                    'attachment; filename="tgdrive-channel-backup-report.json"'
                ),
            },
        )

    @app.post("/api/v1/replica/restore", dependencies=admin)
    async def restore_discovered(request: Request):
        """One-click restore of the backup found in the storage channel."""
        if settings.demo_mode:
            raise HTTPException(403, "Backup restore is disabled in demo mode")
        current = service(request)
        async with current.control:
            return await invoke(current.restore_discovered())

    @app.post("/api/v1/replica/recover", dependencies=admin)
    async def recover(payload: RecoverReplica, request: Request):
        current = service(request)
        async with current.control:
            if current._operation.locked():
                raise HTTPException(
                    409, "Pause and wait for the current part to finish first."
                )
            async with current._operation:
                if payload.activate:
                    candidate = await asyncio.to_thread(
                        current.journal.get, "candidate"
                    )
                    if is_legacy_inline_candidate(candidate):
                        raise legacy_recovery_record_error()
                    if candidate and candidate.get("complete"):
                        catalog = candidate.get("catalog")
                        destination = (
                            catalog.get("storage_channel_id")
                            if isinstance(catalog, dict)
                            else None
                        )
                        if type(destination) is not int or destination >= 0:
                            raise SettingsProblem(
                                "The recovery destination is invalid. "
                                "Inspect recovery again.",
                                status=409,
                            )
                        if payload.confirm_channel != str(destination):
                            raise SettingsProblem(
                                "Type the recovered destination channel ID "
                                "to confirm activation.",
                                status=422,
                            )
                    result = await owned_worker(
                        partial(
                            current.activate,
                            outstanding_bytes=current._remaining_staging_bytes(),
                        )
                    )
                    # Without an open drive the loop applies it right away.
                    current.start()
                    return result
                if payload.target_channel is not None:
                    return await invoke(
                        current.recover_to(
                            payload.target_channel,
                            payload.target_bot_token.get_secret_value()
                            if payload.target_bot_token
                            else "",
                            payload.confirm_channel,
                            catalog_only=payload.catalog_only,
                        )
                    )
                if payload.source_channel is None or payload.bot_token is None:
                    raise HTTPException(
                        422,
                        "Supply the surviving channel, its backup bot "
                        "and the offline recovery key.",
                    )
                return await invoke(
                    current.inspect_recovery(
                        payload.source_channel,
                        payload.bot_token.get_secret_value(),
                        payload.key.get_secret_value() if payload.key else None,
                        payload.message_id,
                    )
                )

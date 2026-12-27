"""Recovery inspection, discovery, copy replay, and activation workflows."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import stat
import time
from collections.abc import Callable, Iterable
from contextlib import closing
from datetime import UTC, datetime
from itertools import batched

from pydantic import SecretStr

from tgdrive.recovery.backup import pin_conflict
from tgdrive.recovery.missing_files import MissingFiles, lost_documents
from tgdrive.replication.replica_activation import (
    apply_activation,
    has_manifest,
    has_staged_file,
    is_legacy_inline_candidate,
    legacy_recovery_record_error,
    load_manifest,
    prepare_activation,
    retire_activation,
)
from tgdrive.replication.replica_state import parts_in
from tgdrive.replication.restore_switch import pending_restore
from tgdrive.replication.staged_snapshot_store import PROGRESS_SECONDS
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.storage.capacity import CapacityUnavailable

logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# A restore does not wait for a check of every document of a very large drive.
# The background check goes through the rest afterwards.
RESTORE_CHECK_DOCUMENTS = 20_000
# A pinned text, picture or deleted message, or the file list of 2.0 and 2.1.
_NOT_A_BACKUP = frozenset(
    {
        "LEGACY_BACKUP_REQUIRES_UPGRADE",
        "REPLICA_DOCUMENT_MISSING",
        "REPLICA_DOCUMENT_TYPE",
        "REPLICA_MESSAGE_MISSING",
    }
)


def _check_summary(missing) -> str:
    summary = (
        "Every file was found in Telegram."
        if missing["complete"]
        else f"{missing['checked']} stored documents were checked. The rest is "
        "checked in the background after the restore."
    )
    if missing["count"]:
        names = ", ".join(row["name"] for row in missing["files"][:5])
        more = missing["count"] - min(5, len(missing["files"]))
        summary = (
            f"{missing['count']} of the files are missing in Telegram and cannot be "
            f"opened: {names}" + (f" and {more} more" if more else "") + ". Every "
            "other checked file is safe."
        )
    return summary


class ReplicaRecovery:
    """Owns Channel Replica recovery inspection, discovery, copy, and activation."""

    def __init__(self, replica):
        self._replica = replica

    def backup_selection(self):
        """Select one retained archive and its own integrity record."""
        replica = self._replica
        choices = []
        saved = replica.journal.get("backup_file")
        if saved and re.fullmatch(r"[a-f0-9]{64}", saved.get("digest", "")):
            path = replica.directory / "replica-bundles" / (saved["digest"] + ".tgdb")
            if path.exists() or path.is_symlink():
                choices.append(
                    (
                        saved.get("created_at", "1970-01-01T00:00:00+00:00"),
                        path,
                        saved.get("sha256"),
                    )
                )
        service = getattr(replica.runtime, "backup", None)
        archives: Callable[[], Iterable[dict]] | None = getattr(
            service, "local_archives", None
        )
        latest = (
            archives()
            if callable(archives)
            else getattr(service, "latest_history", lambda: [])()
        )
        for row in latest:
            if row.get("status") not in {"confirmed", "unverified"}:
                continue
            identity = row.get("id", "")
            if re.fullmatch(r"[A-Za-z0-9_-]{1,128}", identity):
                path = (
                    replica.settings.resolved_cache_dir
                    / "mongo-backups"
                    / (identity + ".tgdb")
                )
                if path.exists() or path.is_symlink():
                    choice = (row["created_at"], path, row.get("sha256"))
                    if not choices or datetime.fromisoformat(
                        choice[0]
                    ) > datetime.fromisoformat(choices[0][0]):
                        choices[:] = [choice]
        return (
            max(choices, key=lambda choice: datetime.fromisoformat(choice[0]))[1:]
            if choices
            else None
        )

    def open_recovery_file(self):
        """Return the verified open file; its caller owns closing that descriptor."""
        selected = self._replica._backup_selection()
        if selected is None:
            raise SettingsProblem(
                "Create and confirm a backup before downloading its recovery file.",
                status=404,
            )
        path, expected = selected
        descriptor = None
        source = None
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
                raise SettingsProblem(
                    "The saved recovery file has unsafe permissions or file type.",
                    status=409,
                )
            source = os.fdopen(descriptor, "rb")
            descriptor = None
            digest = hashlib.file_digest(source, "sha256").hexdigest()
            if not expected or digest != expected:
                raise SettingsProblem(
                    "The saved recovery file changed. "
                    "Create a fresh confirmed backup before downloading.",
                    status=409,
                )
            source.seek(0)
            return path, source
        except BaseException as error:
            if source is not None:
                source.close()
            if isinstance(error, FileNotFoundError):
                raise SettingsProblem(
                    "The saved recovery file is no longer available. "
                    "Refresh and retry.",
                    status=404,
                ) from None
            if isinstance(error, OSError):
                raise SettingsProblem(
                    "The saved recovery file cannot be opened safely. "
                    "Check its permissions and retry.",
                    status=409,
                ) from None
            raise
        finally:
            if descriptor is not None:
                os.close(descriptor)

    def recovery_transport(self, token, credentials=None):
        replica = self._replica
        updates = {"bot_tokens_csv": SecretStr("")}
        if credentials:
            updates.update(
                api_id=credentials["api_id"],
                api_hash=SecretStr(credentials["api_hash"]),
            )
        return replica.factory(replica.settings.model_copy(update=updates), token)

    def check_recovery_wait(self) -> None:
        retry_at = (self._replica.journal.get("status", {}).get("error") or {}).get(
            "retry_at", 0
        )
        if retry_at > time.time():
            raise SettingsProblem(
                "Telegram is waiting before recovery can retry. "
                "Wait for the displayed retry time.",
                code="REPLICA_RETRY_PENDING",
                status=409,
            )

    def save_candidate(self, candidate, *, completed_recovery=None) -> bool:
        replica = self._replica
        with replica.journal.lock:
            state = replica.journal.get_many(
                {"candidate": None, "recovery": None, "status": {}}
            )
            values = {"candidate": candidate}
            if completed_recovery is not None:
                if state["recovery"] != completed_recovery or state["status"].get(
                    "phase"
                ) in {"paused", "disabled"}:
                    return False
                values["status"] = state["status"] | {
                    "phase": "ready_to_activate",
                    "current_file": "",
                    "error": None,
                }
            replica.journal.set_many(values)
            replica._discard_staged(state["candidate"])
            return True

    async def complete_recovery(self, candidate, recovery) -> bool:
        replica = self._replica
        worker = replica._run_worker
        if not await worker(
            replica._save_candidate, candidate, completed_recovery=recovery
        ):
            return False
        # Never queue behind a control waiting for our operation lock. Even an
        # unlocked asyncio.Lock can have queued waiters entitled to acquire first.
        if candidate.get("discovered"):
            try:
                async with asyncio.timeout(0):
                    await replica.control.acquire()
            except TimeoutError:
                return True
            try:
                if await replica._stopped(recovery=True):
                    return True
                await worker(
                    replica.activate,
                    outstanding_bytes=replica._remaining_staging_bytes(),
                )
                replica._wake.set()
            finally:
                replica.control.release()
        return True

    def remember_staged_mapping(self, value, source, destination) -> None:
        """Reuse the copies a backup lists instead of sending every file again."""
        replica = self._replica
        staged = replica._open_staged(value)
        prefix = f"{source['drive_id']}:{source['storage_channel_id']}:{destination}:"
        with closing(staged.copied_documents(parts_in)) as copies:
            for batch in batched(copies, 1000, strict=False):
                if replica._is_stopped():
                    return
                replica.journal.import_copies(prefix, batch)

    async def _open_pin(self, transport, channel, message):
        """Open a pinned backup with this drive's key; the caller discards it."""
        replica = self._replica
        path = replica.directory / (".replica-own-" + secrets.token_hex(12))
        try:
            await transport.download(
                channel,
                message,
                path,
                outstanding_bytes=replica._remaining_staging_bytes(),
            )
            return await replica._staged_worker(
                replica._read_bundle,
                path,
                replica.key(),
                outstanding_bytes=replica._remaining_staging_bytes(),
            )
        finally:
            path.unlink(missing_ok=True)

    async def check_replaced_pin(self, transport, channel, catalog) -> None:
        """Never hide a backup that this installation did not make.

        The first backup after a restore or an upgrade follows the file that the
        drive came from, which can be newer or have an older key.
        """
        from tgdrive.recovery.staged_snapshot import RecoveryResourceLimit
        from tgdrive.replication.replica_transport import ReplicaTransportError

        replica = self._replica
        current = await transport.pinned_message(channel)
        if current is None:
            return

        main = channel == replica.settings.storage_channel
        point = await replica._run_worker(replica.journal.get, "restore_point") or {}

        def known():
            if (channel, current) in {
                (point.get("source_channel"), point.get("source_message_id")),
                (point.get("backup_channel"), point.get("backup_message_id")),
            }:
                return True
            own = {"channel_id": channel, "message_id": current}
            backups = replica.runtime.mongo.db.backups
            return replica.journal.owns_publication(channel, current) or (
                main and backups.find_one(own) is not None
            )

        if await replica._run_worker(known):
            return
        first = not point
        bundle = None
        try:
            bundle = await self._open_pin(transport, channel, current)
            pinned = bundle["catalog"]
            allowed = pinned["drive_id"] == catalog["drive_id"] and (
                first or pinned["revision"] <= catalog["revision"]
            )
        except ReplicaTransportError as error:
            if error.code in _NOT_A_BACKUP:
                return
            raise
        except RecoveryResourceLimit:
            raise
        except SettingsProblem, ValueError:
            allowed = first
        finally:
            await replica._run_worker(replica._discard_staged, bundle)
        if not allowed:
            raise SettingsProblem(
                pin_conflict("storage channel" if main else "backup channel"),
                code="REPLICA_PIN_CHANGED",
                status=409,
            )

    async def read_own_backup(self, transport, channel, message):
        """Open the pin of a channel that this drive used for its backup before.

        The caller discards the result. Every other pinned message is refused, so
        that a backup which is newer or belongs to another drive is never replaced.
        """
        from tgdrive.replication.replica_transport import ReplicaTransportError

        replica = self._replica
        refused = SettingsProblem(
            "The destination already has a pinned message. Use a new dedicated "
            "private channel, or inspect its existing recovery point instead "
            "of overwriting it.",
            status=409,
        )
        try:
            bundle = await self._open_pin(transport, channel, message)
        except ReplicaTransportError as error:
            if error.retryable:
                raise
            raise refused from None
        except SettingsProblem, ValueError:
            raise refused from None
        store = replica.runtime.store
        catalog, copies = bundle["catalog"], bundle.get("replica_catalog") or {}
        if (
            catalog["drive_id"] == store.drive_id
            and catalog["storage_channel_id"] == replica.settings.storage_channel
            and copies.get("storage_channel_id") == channel
            and catalog["revision"] <= store.revision
        ):
            return bundle
        await replica._run_worker(replica._discard_staged, bundle)
        raise refused

    async def keep_backup_channel(self, candidate, bundle) -> None:
        """Carry the second channel over, so it protects the restored drive too."""
        from tgdrive.replication.replica_transport import ReplicaTransportError

        backup, token = bundle.get("replica_catalog"), bundle.get("recovery_token")
        if (
            backup is None
            or not token
            or backup["storage_channel_id"]
            == candidate["catalog"]["storage_channel_id"]
        ):
            return
        replica = self._replica
        channel = backup["storage_channel_id"]
        transport = self.recovery_transport(token, bundle["credentials"])
        try:
            await transport.start()
            await transport.inspect(channel)
        except ReplicaTransportError as error:
            # A passing problem must not switch the second backup off for good.
            if not error.retryable:
                await replica._run_worker(
                    replica.report,
                    "warning",
                    "The backup channel in this file cannot be used now. "
                    "Set up Channel Backup again after the restore.",
                )
                return
        finally:
            await transport.close()
        candidate["backup_config"] = {"channel": channel, "token": token}

    async def check_restore_target(self, drive_id) -> None:
        """Restore only onto the same drive or a new, unused one."""
        replica = self._replica
        current = getattr(replica.runtime, "store", None)
        if current is None or current.drive_id == drive_id:
            return
        from tgdrive.recovery.mongo_backup import check_restore_destination

        try:
            await replica._run_worker(
                check_restore_destination, replica.runtime.mongo, allow_pristine=True
            )
        except FileExistsError:
            raise SettingsProblem(
                "This backup belongs to another drive. "
                "Restore into an empty installation.",
                status=409,
            ) from None

    def queue_recovery(self, recovery) -> None:
        replica = self._replica
        with replica.journal.lock:
            self.check_recovery_wait()
            state = replica.journal.get("status", {})
            replica.journal.set_many(
                {
                    "recovery": recovery,
                    "status": state | {"phase": "recovering", "error": None},
                }
            )

    async def inspect_recovery(self, source, token, key, message_id=None):
        from tgdrive.replication.replica_transport import ReplicaTransportError

        replica = self._replica
        worker = replica._run_worker
        await worker(self.check_recovery_wait)
        transport = replica.factory(replica.settings, token)
        path = replica.directory / (".replica-inspect-" + secrets.token_hex(12))
        bundle = None
        try:
            await transport.start()
            await transport.inspect(source)
            inspected_id = await transport.download(
                source,
                message_id,
                path,
                outstanding_bytes=replica._remaining_staging_bytes(),
            )
            key = key or replica.key()
            bundle = await replica._staged_worker(
                replica._read_bundle,
                path,
                key,
                outstanding_bytes=replica._remaining_staging_bytes(),
            )
            catalog = next(
                (
                    bundle[name]
                    for name in ("replica_catalog", "catalog")
                    if bundle.get(name) is not None
                    and bundle[name].get("storage_channel_id") == source
                ),
                None,
            )
            if catalog is None:
                raise ValueError(
                    "This restore point does not belong to the selected channel"
                )
            await self.check_restore_target(catalog["drive_id"])
            await worker(
                replica._save_candidate,
                {
                    "catalog": catalog,
                    "credentials": bundle["credentials"],
                    "token": token,
                    # An older file has its own key; new backups use this drive's.
                    "key": replica.key(),
                    "complete": False,
                    **replica._staged_fields(bundle),
                    "source_is_backup": source
                    != bundle["catalog"]["storage_channel_id"],
                    "inspection": {
                        "source_channel": source,
                        "source_message_id": inspected_id,
                        "revision": catalog["revision"],
                        "created_at": _now(),
                    },
                },
            )
            await worker(replica.update, phase="paused", error=None)
            await worker(
                replica.report,
                "info",
                "Authenticated restore point inspected. "
                "No live files or configuration changed.",
            )
        except ReplicaTransportError as error:
            if error.retry_after:
                await worker(replica._record_failure, error)
            raise
        finally:
            path.unlink(missing_ok=True)
            await worker(replica._discard_staged, bundle)
            await transport.close()
        return await worker(replica.status)

    async def discover_backup(self) -> bool:
        """Find the pinned backup in the main channel using the env's bot tokens.

        Returns True when a candidate was saved for one-click restore and False
        only after a usable storage channel expressly reports no pin.
        An incomplete or unrecognized check raises.
        """
        from tgdrive.replication.replica_transport import ReplicaTransportError

        replica = self._replica
        worker = replica._run_worker
        await worker(self.check_recovery_wait)
        channel = replica.settings.storage_channel
        key = replica.key()
        last = pin_error = None
        for token in replica.settings.bot_tokens:
            transport = self.recovery_transport(token)
            path = replica.directory / (".replica-discover-" + secrets.token_hex(12))
            bundle = None
            pinned = None
            try:
                await transport.start()
                pinned = await transport.pinned_message(
                    channel, writable_if_unpinned=True
                )
                if pinned is None:
                    if pin_error is not None:
                        continue
                    return False
                await transport.download(
                    channel,
                    pinned,
                    path,
                    outstanding_bytes=replica._remaining_staging_bytes(),
                )
                bundle = await replica._staged_worker(
                    replica._read_bundle,
                    path,
                    key,
                    outstanding_bytes=replica._remaining_staging_bytes(),
                )
                return await self.save_discovery(bundle, channel, token, key)
            except ReplicaTransportError as error:
                if error.retry_after:
                    await worker(replica._record_failure, error, startup_discovery=True)
                    await worker(self.check_recovery_wait)
                    raise
                if pinned is not None:
                    pin_error = error
                last = error
            finally:
                path.unlink(missing_ok=True)
                await worker(replica._discard_staged, bundle)
                await transport.close()
        last = pin_error or last
        if last is None:
            last = ReplicaTransportError(
                "No storage bot is configured to verify the Telegram backup pin.",
                "REPLICA_ACCESS",
            )
        raise (await worker(replica._record_failure, last, startup_discovery=True))

    async def save_discovery(self, bundle, channel, token, key) -> bool:
        replica = self._replica
        worker = replica._run_worker
        catalog = next(
            (
                bundle[name]
                for name in ("catalog", "replica_catalog")
                if bundle.get(name) is not None
                and bundle[name]["storage_channel_id"] == channel
            ),
            None,
        )
        if catalog is None:
            raise SettingsProblem(
                "The pinned TGDrive backup belongs to another Telegram channel.",
                code="REPLICA_SOURCE_MISMATCH",
                status=409,
            )
        candidate = {
            "catalog": catalog,
            "credentials": bundle["credentials"],
            "token": token,
            "key": key,
            "complete": False,
            **replica._staged_fields(bundle),
            "source_is_backup": channel != bundle["catalog"]["storage_channel_id"],
            "discovered": True,
            "inspection": {
                "source_channel": channel,
                "revision": catalog["revision"],
                "created_at": bundle["created_at"],
            },
        }
        await self.keep_backup_channel(candidate, bundle)
        await worker(replica._save_candidate, candidate)
        await worker(replica.update, phase="paused", error=None)
        await worker(
            replica.report,
            "info",
            "Found the latest backup in the storage channel. "
            "Choose Restore drive to bring it back.",
        )
        return True

    async def restore_discovered(self):
        """One-click restore of a discovered backup onto its own channel."""
        replica = self._replica
        candidate = await replica._run_worker(replica.journal.get, "candidate")
        if is_legacy_inline_candidate(candidate):
            raise legacy_recovery_record_error()
        if not candidate or not candidate.get("discovered"):
            raise SettingsProblem("No discovered backup is waiting.", status=409)
        channel = candidate["catalog"]["storage_channel_id"]
        return await self.recover_to(
            channel, candidate["token"], str(channel), catalog_only=True
        )

    async def inspect_file(self, path, key, source=None, token=None):
        """Authenticate a saved file before probing its recorded channels."""
        replica = self._replica
        worker = replica._run_worker
        await worker(replica._check_saved_state)
        await worker(self.check_recovery_wait)
        bundle = await replica._staged_worker(
            replica._read_bundle,
            path,
            key,
            outstanding_bytes=replica._remaining_staging_bytes(),
        )
        try:
            return await self.inspect_file_bundle(bundle, key, source, token)
        finally:
            await worker(replica._discard_staged, bundle)

    async def inspect_file_bundle(self, bundle, key, source, token):
        from tgdrive.replication.replica_transport import ReplicaTransportError

        replica = self._replica
        worker = replica._run_worker
        catalogs = [bundle["catalog"]]
        if bundle.get("replica_catalog") is not None:
            catalogs.append(bundle["replica_catalog"])
        if source is not None:
            catalogs = [
                catalog
                for catalog in catalogs
                if catalog["storage_channel_id"] == source
            ]
            if not catalogs:
                raise SettingsProblem(
                    "The selected channel is not recorded in this recovery file."
                )
        await self.check_restore_target(bundle["catalog"]["drive_id"])
        tokens = (
            [token]
            if token
            else list(
                dict.fromkeys(
                    [bundle.get("recovery_token"), *bundle["credentials"]["bot_tokens"]]
                )
            )
        )
        selected = None
        for catalog in catalogs:
            for access in tokens:
                if not access:
                    continue
                transport = self.recovery_transport(access, bundle["credentials"])
                try:
                    await transport.start()
                    await transport.inspect(catalog["storage_channel_id"])
                    selected = catalog, access
                except ReplicaTransportError as error:
                    if (
                        getattr(error, "retry_after", None)
                        or getattr(error, "code", None) == "REPLICA_FLOOD_WAIT"
                    ):
                        raise (await worker(replica._record_failure, error)) from None
                finally:
                    await transport.close()
                if selected:
                    break
            if selected:
                break
        if selected is None:
            raise SettingsProblem(
                "No recorded channel could be accessed. Supply a surviving channel "
                "and a working bot token with administrator access.",
                code="RECOVERY_ACCESS_REQUIRED",
            )
        catalog, access = selected
        candidate = {
            "catalog": catalog,
            "credentials": bundle["credentials"],
            "token": access,
            "key": replica.key(),
            "complete": False,
            "source_is_backup": catalog["storage_channel_id"]
            != bundle["catalog"]["storage_channel_id"],
            "inspection": {
                "source_channel": catalog["storage_channel_id"],
                "revision": catalog["revision"],
                "created_at": _now(),
            },
        }
        candidate.update(replica._staged_fields(bundle))
        await self.keep_backup_channel(candidate, bundle)
        await worker(replica._save_candidate, candidate)
        await worker(replica.update, phase="paused", error=None)
        await worker(
            replica.report,
            "info",
            "Recovery file opened. Review the restore destination; "
            "live data is unchanged.",
        )
        return await worker(replica.status)

    async def recover_to(
        self, target, target_token, confirmation, *, catalog_only: bool = False
    ):
        replica = self._replica
        worker = replica._run_worker
        await worker(replica._check_saved_state)
        await worker(self.check_recovery_wait)
        candidate = await worker(replica.journal.get, "candidate")
        if is_legacy_inline_candidate(candidate):
            raise legacy_recovery_record_error()
        if not candidate or confirmation != str(target) or target >= 0:
            raise SettingsProblem(
                "Inspect a restore point, then type the new destination "
                "channel ID exactly."
            )
        source = candidate["catalog"]["storage_channel_id"]
        if source == target and not catalog_only:
            raise SettingsProblem("Recovery requires a different destination channel.")
        if catalog_only and target != source:
            raise SettingsProblem(
                "Database-only recovery must use the inspected surviving channel."
            )
        if catalog_only and not target_token:
            from tgdrive.replication.replica_transport import ReplicaTransportError

            for saved_token in dict.fromkeys(
                [*candidate["credentials"]["bot_tokens"], candidate["token"]]
            ):
                backup = candidate.get("backup_config")
                if (
                    backup
                    and saved_token.split(":")[0] == backup["token"].split(":")[0]
                ):
                    continue
                probe = self.recovery_transport(saved_token, candidate["credentials"])
                try:
                    await probe.start()
                    await probe.inspect(source)
                    target_token = saved_token
                    break
                except ReplicaTransportError as error:
                    if error.retry_after:
                        raise (await worker(replica._record_failure, error)) from None
                finally:
                    await probe.close()
        if not target_token or (
            not catalog_only
            and target_token.split(":")[0] == candidate["token"].split(":")[0]
        ):
            raise SettingsProblem("Supply a new main bot distinct from the backup bot.")
        saved_backup = candidate.get("backup_config")
        if (
            saved_backup
            and saved_backup["token"].split(":")[0] == target_token.split(":")[0]
        ):
            raise SettingsProblem(
                "Enter a separate main bot token to keep "
                "the surviving backup independent."
            )
        registry = getattr(replica.runtime, "registry", None)
        if registry and any(
            r.committed.status in {"queued", "running", "cancelling"}
            for r in registry.list()
        ):
            raise SettingsProblem(
                "Cancel or finish all transfers before recovery. Their existing "
                "channel references must not replay after recovery.",
                status=409,
            )
        await worker(
            self.queue_recovery,
            {
                "target": target,
                "target_token": target_token,
                "catalog_only": catalog_only,
            },
        )
        replica.start()
        return await worker(replica.status)

    async def recover_copy(self, recovery) -> None:
        replica = self._replica
        worker = replica._run_worker
        if await replica._stopped(recovery=True):
            return
        candidate = await worker(replica.journal.get, "candidate")
        if is_legacy_inline_candidate(candidate):
            raise legacy_recovery_record_error()
        if (
            candidate.get("complete")
            and candidate["catalog"]["storage_channel_id"] == recovery["target"]
        ):
            await replica._complete_recovery(candidate, recovery)
            return
        source = candidate["catalog"]["storage_channel_id"]
        transport = self.recovery_transport(
            candidate["token"], candidate["credentials"]
        )
        try:
            await transport.start()
            await transport.inspect(source)
            if recovery["target"] != source:
                await transport.inspect(recovery["target"])
            target_pin = await transport.pinned_message(recovery["target"])
            if await replica._stopped(recovery=True):
                return
            reservation = {
                "drive_id": candidate["catalog"]["drive_id"],
                "source": source,
                "target": recovery["target"],
            }
            if (
                not recovery.get("catalog_only")
                and (await worker(replica.journal.get, "recovery_destination"))
                != reservation
            ):
                if target_pin is not None:
                    raise SettingsProblem(
                        "The replacement channel already has a pinned message. "
                        "Use a new dedicated private channel.",
                        status=409,
                    )
                await worker(replica.journal.set, "recovery_destination", reservation)
            if recovery["target_token"] != candidate["token"]:
                # The source was already authenticated. A second connection for
                # the same bot would contend for its SQLite session.
                probe = self.recovery_transport(
                    recovery["target_token"], candidate["credentials"]
                )
                try:
                    await probe.start()
                    await probe.inspect(recovery["target"])
                finally:
                    await probe.close()
            if await replica._stopped(recovery=True):
                return
            await worker(replica.update, phase="recovering", error=None)
            try:
                await self.recover_staged(transport, candidate, recovery, target_pin)
            except FileNotFoundError:
                if not await worker(self.clear_lost_recovery):
                    raise
        finally:
            await transport.close()
            await worker(replica._discard_staged, candidate)

    async def recover_staged(self, transport, candidate, recovery, target_pin) -> None:
        replica = self._replica
        worker = replica._run_worker
        source, target = candidate["catalog"]["storage_channel_id"], recovery["target"]
        staged = await worker(replica._open_staged, candidate)
        mapping = None
        derived = None
        try:
            if recovery.get("catalog_only"):
                missing = await self.check_documents(transport, candidate, staged)
                if missing is None:
                    return
            else:
                mapping = await replica._copy_staged(
                    transport, candidate, target, recovery=True
                )
                if mapping is None:
                    return
                missing = await worker(replica._missing_copies, mapping)
            if await replica._stopped(recovery=True):
                return
            if (
                target_pin is not None
                and not recovery.get("catalog_only")
                and not (
                    await worker(replica.journal.owns_publication, target, target_pin)
                )
            ):
                await self.verify_staged_pin(
                    transport, target, target_pin, candidate, mapping
                )
            tokens = [recovery["target_token"]]
            if recovery.get("catalog_only"):
                # The channel stays the same, so its other storage bots still work.
                skip = {
                    token.split(":")[0]
                    for token in (
                        *tokens,
                        (candidate.get("backup_config") or {}).get("token", ""),
                    )
                }
                tokens += [
                    token
                    for token in candidate["credentials"]["bot_tokens"]
                    if token.split(":")[0] not in skip
                ]
            credentials = dict(candidate["credentials"], bot_tokens=tokens)
            options = {
                "node_channel": source
                if source != staged.catalog["storage_channel_id"]
                else None,
                "target_channel": target,
            }
            if mapping is not None:
                options.update(
                    copy_mapping=mapping, replica_channel=source, reverse=True
                )
                published = await replica._publish(
                    transport,
                    target,
                    source,
                    credentials,
                    candidate["key"],
                    recovery_token=candidate["token"],
                    pin_source=True,
                    staged_value=candidate,
                    staged_options=options,
                    expected_recovery=recovery,
                )
                if published is None:
                    return
                candidate["backup_config"] = {
                    "channel": source,
                    "token": candidate["token"],
                }
            elif candidate.get("backup_config"):
                options["replica_channel"] = candidate["backup_config"]["channel"]
            derived = await replica._staged_worker(
                replica._derive_staged,
                candidate,
                credentials,
                options,
                outstanding_bytes=replica._remaining_staging_bytes(),
            )
            if await replica._stopped(recovery=True):
                return
            if candidate.get("backup_config"):
                await worker(
                    self.remember_staged_mapping,
                    derived,
                    derived["catalog"],
                    candidate["backup_config"]["channel"],
                )
                if await replica._stopped(recovery=True):
                    return
            if recovery.get("catalog_only"):
                await worker(
                    replica.journal.set_many,
                    {
                        "restore_point": candidate["inspection"],
                        "restore_point_key": candidate["key"],
                        "credentials_digest": hashlib.sha256(
                            json.dumps(credentials, sort_keys=True).encode()
                        ).hexdigest(),
                    },
                )
            completed = (
                candidate
                | derived
                | {
                    "complete": True,
                    "source_is_backup": False,
                    "missing_files": missing | {"checked_at": _now()},
                }
            )
            if completed.get("backup_config", {}).get("channel") == target:
                completed.pop("backup_config")
            if not await replica._complete_recovery(completed, recovery):
                return
            await worker(replica.journal.set, "restore_check", None)
            await worker(
                replica.report,
                "warning" if missing["count"] else "info",
                _check_summary(missing)
                + (
                    ""
                    if candidate.get("discovered")
                    else " Review and activate to switch TGDrive."
                ),
            )
        finally:
            if mapping is not None:
                await worker(mapping.close)
            if derived is not None:
                await worker(replica._discard_staged, derived)

    async def check_documents(self, transport, candidate, staged):
        """List files whose documents are gone; they never stop a restore.

        Progress is saved, so a pause or restart continues where it stopped.
        When Telegram asks for a pause, the background check does the rest.
        Returns ``None`` when the owner paused.
        """
        from tgdrive.replication.replica_transport import ReplicaTransportError

        replica = self._replica
        worker = replica._run_worker
        source = candidate["catalog"]["storage_channel_id"]
        identity = {"staged": candidate["staged"]["sha256"], "channel": source}
        saved = await worker(replica.journal.get, "restore_check") or {}
        if any(saved.get(name) != value for name, value in identity.items()):
            saved = {}
        missing, files = MissingFiles(saved.get("missing")), saved.get("files", 0)
        checked_to = saved.get("sequence", 0)
        total = {"total_files": staged.file_count, "total_bytes": staged.total_bytes}
        await worker(replica.update, done_files=files, **total)
        reported = time.monotonic()

        async def check(group):
            return await transport.unusable_documents(source, group)

        async def save():
            await worker(replica.update, done_files=files, **total)
            await worker(
                replica.journal.set,
                "restore_check",
                identity
                | {"sequence": checked_to, "files": files, "missing": missing.value()},
            )

        pages = replica._staged_store().documents(staged, source, checked_to)
        async for sequence, found, documents in pages:
            if await replica._stopped(recovery=True):
                return None
            if missing.checked >= RESTORE_CHECK_DOCUMENTS:
                return missing.value() | {"complete": False}
            try:
                lost = await lost_documents(check, documents)
            except ReplicaTransportError as error:
                await save()
                if error.code != "REPLICA_FLOOD_WAIT":
                    raise
                # This only lists files, so a pause must not hold up the restore.
                return missing.value() | {"complete": False}
            missing.add(documents, lost)
            files, checked_to = files + found, sequence
            if time.monotonic() - reported >= PROGRESS_SECONDS:
                await save()
                reported = time.monotonic()
        await worker(replica.update, done_files=files, **total)
        return missing.value() | {"complete": True}

    async def verify_staged_pin(
        self, transport, channel, message, candidate, mapping
    ) -> None:
        replica = self._replica
        worker = replica._run_worker
        path = replica.directory / (".replica-pin-" + secrets.token_hex(12))
        pinned = None
        try:
            await transport.download(
                channel,
                message,
                path,
                outstanding_bytes=replica._remaining_staging_bytes(),
            )
            pinned = await replica._staged_worker(
                replica._read_bundle,
                path,
                candidate["key"],
                outstanding_bytes=replica._remaining_staging_bytes(),
            )
            if not await worker(
                replica._staged_pin_matches, pinned, candidate, mapping, channel
            ):
                raise ValueError(
                    "The replacement channel pin changed outside this recovery. "
                    "Nothing was activated."
                )
        finally:
            path.unlink(missing_ok=True)
            if pinned is not None and "staged" in pinned:
                await worker(replica._discard_staged, pinned)

    def activate(self, *, outstanding_bytes: int = 0):
        replica = self._replica
        replica._check_saved_state()
        candidate = replica.journal.get("candidate")
        if is_legacy_inline_candidate(candidate):
            raise legacy_recovery_record_error()
        if not candidate or not candidate.get("complete"):
            raise SettingsProblem(
                "Complete and verify recovery before activation.", status=409
            )
        try:
            identity = prepare_activation(
                replica.settings, candidate, outstanding_bytes=outstanding_bytes
            )
        except OSError as error:
            raise SettingsProblem(
                "Cannot stage recovery activation intent. Check the backing-capacity "
                "probe and free space after upload commitments, then retry.",
                status=503 if isinstance(error, CapacityUnavailable) else 507,
            ) from None
        replica.journal.set(
            "activation",
            {"id": identity, "replaces": replica.settings.storage_channel},
        )
        if self.applies_now():
            # The backup loop does this next; see apply_now().
            replica.update(phase="recovering", current_file="", error=None)
            replica.report("info", "Writing the restored drive to MongoDB.")
        else:
            replica.update(phase="restart_required")
            replica.report(
                "info",
                "Recovery activation saved. Restart TGDrive; "
                "the former catalog is preserved.",
            )
        return replica.status()

    def applies_now(self) -> bool:
        """A process without an open drive can switch before it restarts.

        Waiting for the restart would lose the restore when the new container
        gets an empty DATA_DIR.
        """
        runtime = self._replica.runtime
        return (
            getattr(runtime, "store", None) is None
            and bool(getattr(runtime, "recovery_only", False))
            and getattr(runtime, "mongo", None) is not None
        )

    async def apply_now(self) -> None:
        replica = self._replica
        worker = replica._run_worker
        await worker(apply_activation, replica.settings, replica.runtime.mongo)
        saved = await worker(
            replica.journal.get_many, {"activation": None, "candidate": None}
        )
        if not await worker(
            self.activation_applied, saved["activation"], saved["candidate"]
        ):
            await worker(self.clear_lost_recovery)
            return
        await worker(
            replica.update, phase="restart_required", current_file="", error=None
        )
        await worker(
            replica.report,
            "info",
            "The drive is restored in MongoDB. Restart TGDrive to open it.",
        )

    def activation_applied(self, activation, candidate) -> bool:
        """Return whether the catalog in MongoDB proves this restore was applied."""
        replica = self._replica
        row = replica.runtime.mongo.db.catalog.find_one({"_id": "catalog"}) or {}
        applied = row.get("replica_activation_id")
        if isinstance(activation, dict):
            return applied == activation["id"]
        # Earlier releases saved only that some activation was pending.
        if manifest := load_manifest(replica.settings):
            return applied == manifest["id"]
        catalog = (candidate or {}).get("catalog") or {}
        return (
            bool(applied)
            and row.get("drive_id") == catalog.get("drive_id")
            and row.get("storage_channel_id") == catalog.get("storage_channel_id")
            and row.get("revision", 0) >= catalog.get("revision", 0)
        )

    def clear_lost_recovery(self) -> bool:
        """Forget a restore whose files vanished with DATA_DIR before it was applied.

        MongoDB remembers the restore, but its record and index are local. The
        backup channel, its copies and the live drive are not touched.
        """
        replica = self._replica
        with replica.journal.lock:
            saved = replica.journal.get_many(
                {
                    "activation": None,
                    "candidate": None,
                    "recovery": None,
                    "config": {},
                    "status": {},
                }
            )
            activation, candidate = saved["activation"], saved["candidate"]
            if not (activation or candidate or saved["recovery"]):
                return False
            if is_legacy_inline_candidate(candidate):
                return False
            if activation:
                step = pending_restore(replica.runtime.mongo) or {}
                if (
                    has_manifest(replica.settings)
                    or step.get("phase") == "switching"
                    or self.activation_applied(activation, candidate)
                ):
                    return False
            lost_files = not candidate or not has_staged_file(
                replica.settings, candidate.get("staged")
            )
            if not activation and not lost_files:
                return False
            replica.journal.set_many(
                {
                    "activation": None,
                    "recovery": None,
                    "candidate": None if lost_files else candidate,
                    "status": saved["status"]
                    | {
                        "phase": "ready_to_activate"
                        if not lost_files
                        else "idle"
                        if saved["config"].get("enabled")
                        else "disabled",
                        "current_file": "",
                        "error": None,
                    },
                }
            )
        replica.report(
            "warning",
            "A prepared restore was lost, because DATA_DIR was replaced before it "
            "was applied. Nothing was changed. Start the restore again, and keep "
            "DATA_DIR on a persistent volume.",
        )
        return True

    def complete_activation(self) -> None:
        """Finalize journal state on startup after Recovery Activation completes."""
        replica = self._replica
        with replica.journal.lock:
            saved = replica.journal.get_many(
                {"activation": None, "candidate": None, "status": {}}
            )
            activation, candidate = saved["activation"], saved["candidate"] or {}
            if activation and not self.activation_applied(activation, candidate):
                self.clear_lost_recovery()
                return
            if activation:
                backup_config = candidate.get("backup_config")
                replica.journal.set_many(
                    {
                        "activation": None,
                        "recovery": None,
                        "candidate": None,
                        "job": None,
                        "missing_files": candidate.get("missing_files"),
                        # Both describe the drive before the restore.
                        "document_check": None,
                        "restore_test": None,
                        "config": dict(backup_config, enabled=True)
                        if backup_config
                        else {},
                        "status": saved["status"]
                        | {
                            "phase": "idle" if backup_config else "disabled",
                            "protected_revision": 0,
                            "failures": 0,
                            "error": None,
                        },
                    }
                )
        replaced = activation.get("replaces") if isinstance(activation, dict) else None
        try:
            retire_activation(replica.settings, replaced)
            replica._discard_staged(candidate)
        except Exception as error:
            # The drive is restored and open; only private leftovers remain.
            logger.warning(
                "Could not remove the files of the finished restore (%s)",
                type(error).__name__,
            )
        channel = (candidate.get("catalog") or {}).get("storage_channel_id")
        if replaced is not None and channel not in {None, replaced}:
            replica.report(
                "warning",
                f"The restored drive uses storage channel {channel}. Set "
                f"STORAGE_CHANNEL={channel} in the deployment, so a new server "
                "opens the right channel.",
            )

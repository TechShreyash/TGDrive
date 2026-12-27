"""Authenticated controls for disposable media storage and origin capacity."""

from __future__ import annotations

import asyncio
import os
import resource
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from tgdrive.core.system_resources import cpu_snapshot, memory_snapshot
from tgdrive.observability.log_descriptions import SystemOperation
from tgdrive.observability.owner_logs_api import log_operation
from tgdrive.observability.server_timings import timings_snapshot
from tgdrive.settings.performance_preferences import get_performance_settings
from tgdrive.storage.capacity import measure_capacity
from tgdrive.transfers.staging import (
    capture_staging,
    measure_staging_claims,
    staging_and_disk_stats,
)

DATABASE_SIZE_SECONDS = 60.0
PERFORMANCE_SECTIONS = (
    "bandwidth",
    "cache",
    "database",
    "diagnosis",
    "drive",
    "management_stats",
    "server",
    "telegram",
    "timings",
    "traffic",
    "tuning",
)
# "cache" without its list of files, for a page that reads it every few seconds.
CACHE_USAGE = "cache_usage"


class PrepareFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1)


class ClearCache(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_id: str | None = Field(default=None, min_length=1, max_length=128)


def system_snapshot(settings):
    sampled_at = time.time()
    capacity = measure_capacity(
        settings.resolved_data_dir,
        probe_directory=getattr(settings, "data_backing_capacity_dir", None),
    )
    usage = capacity.filesystem
    disk = {
        "available": usage is not None,
        "total_bytes": usage.total if usage else 0,
        "free_bytes": usage.free if usage else 0,
        "used_bytes": usage.used if usage else 0,
        "capacity": capacity.as_dict(
            reserve_bytes=getattr(settings, "cache_min_free_bytes", 0)
        ),
    }
    memory = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            name, value = line.split(":", 1)
            if name in {"MemTotal", "MemAvailable"}:
                memory[name] = int(value.strip().split()[0]) * 1024
    except OSError, ValueError:
        pass
    measured_memory = memory_snapshot()
    memory["cgroup_limit"] = measured_memory["cgroup_limit_bytes"]
    memory["cgroup_current"] = (
        measured_memory["used_bytes"] if measured_memory["scope"] == "cgroup" else None
    )
    try:
        load = list(os.getloadavg())
    except OSError, AttributeError:
        load = []
    current_rss = None
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                current_rss = int(line.split()[1]) * 1024
                break
    except OSError, ValueError, IndexError:
        pass
    return {
        "at": time.time(),
        "memory": memory,
        "process_rss_bytes": current_rss,
        "cpu_count": os.cpu_count(),
        "process_peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        * (1 if sys.platform == "darwin" else 1024),
        "load_average": load,
        "disk": disk,
        "staging_budget_bytes": settings.staging_budget_bytes,
        "resource_summary": {
            "sampled_at": sampled_at,
            "memory": measured_memory,
            "cpu": cpu_snapshot(),
            "storage": {
                "data": disk["capacity"],
                "cache": measure_capacity(
                    settings.resolved_cache_dir,
                    probe_directory=getattr(
                        settings, "cache_backing_capacity_dir", None
                    ),
                ).as_dict(reserve_bytes=getattr(settings, "min_free_bytes", 0)),
            },
        },
    }


def database_snapshot(runtime):
    """MongoDB data plus index size; the database, not TGDrive, caps the drive."""
    try:
        stats = runtime.mongo.db.command("dbStats")
    except Exception:
        return None
    total = stats.get("totalSize")
    if total is None:
        storage, indexes = stats.get("storageSize"), stats.get("indexSize")
        if storage is None or indexes is None:
            return None
        total = storage + indexes
    return {
        "used_bytes": int(total),
        "index_bytes": int(stats.get("indexSize") or 0),
        "objects": int(stats.get("objects") or 0),
        "volume_total_bytes": int(stats.get("fsTotalSize") or 0),
    }


def register_performance_routes(
    app, settings, *, require_admin, get_runtime, get_store
):
    admin = [Depends(require_admin)]
    database_reading: tuple[float, dict[str, int] | None] = (0.0, None)

    async def service(request):
        value = get_performance_settings(settings, get_runtime(request))
        await value.initialize()
        return value

    def response(value, **headers):
        return JSONResponse(value, headers={"Cache-Control": "no-store", **headers})

    def media_manager(request):
        manager = getattr(get_runtime(request), "preloads", None)
        if manager is None:
            raise HTTPException(503, "Media storage is not available yet")
        return manager

    @app.get("/api/v1/settings/performance", dependencies=admin)
    async def preferences(request: Request):
        value = await service(request)
        return response(await value.snapshot(), ETag=value.etag())

    @app.patch(
        "/api/v1/settings/performance",
        dependencies=[
            *admin,
            Depends(
                log_operation(SystemOperation.PERFORMANCE_SETTINGS), scope="function"
            ),
        ],
    )
    async def update_preferences(request: Request, changes: dict[str, Any]):
        value = await service(request)
        try:
            result = await value.save(changes, expected=request.headers.get("if-match"))
        except ValidationError:
            raise HTTPException(
                422, "Invalid performance settings. Check values and supported limits."
            ) from None
        return response(result, ETag=value.etag())

    @app.get("/api/v1/preloads", dependencies=admin)
    async def preloads(request: Request):
        await service(request)
        manager = media_manager(request)
        manager.cache.backfill_metadata(get_store(request), settings.storage_channel)
        return response(await manager.snapshot())

    @app.post("/api/v1/preloads", dependencies=admin, status_code=202)
    async def prepare(payload: PrepareFile, request: Request):
        await service(request)
        store, runtime = get_store(request), get_runtime(request)
        manager = media_manager(request)
        path = await asyncio.to_thread(
            store.resolve_id, payload.path.rstrip("/").rsplit("/", 1)[-1]
        )
        data = await asyncio.to_thread(store.get_file, path)

        async def authorize():
            # Deletion, trash and recovery must stop background work too.
            from tgdrive.core.runtime import drive_admission

            if drive_admission(runtime, check_replica=False).blocks_media_and_shares:
                raise HTTPException(409, "Drive recovery is required")
            current = await asyncio.to_thread(
                store.get_file, "/" + data["id"] if "id" in data else path
            )
            if any(
                current.get(key) != data.get(key)
                for key in ("message_id", "size", "parts")
            ):
                raise HTTPException(
                    409, "The file changed during preparation; request the new version"
                )

        try:
            job = await manager.prepare(
                channel_id=settings.storage_channel,
                message_id=data["message_id"],
                size=data["size"],
                name=data["name"],
                parts=data.get("parts"),
                authorize=authorize,
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        return JSONResponse(job, status_code=202, headers={"Cache-Control": "no-store"})

    @app.post(
        "/api/v1/preloads/clear",
        dependencies=[
            *admin,
            Depends(
                log_operation(SystemOperation.CLEAR_PRELOAD_CACHE), scope="function"
            ),
        ],
    )
    async def clear(payload: ClearCache, request: Request):
        await service(request)
        await media_manager(request).clear(payload.file_id)
        return response({"status": "ok"})

    @app.post("/api/v1/preloads/{job_id}/cancel", dependencies=admin)
    async def cancel(job_id: str, request: Request):
        await service(request)
        try:
            await media_manager(request).cancel(job_id)
        except KeyError:
            raise HTTPException(404, "Preload job not found") from None
        return response({"status": "ok"})

    async def database_size(runtime):
        """The totals change slowly and MongoDB computes them, so reuse them."""
        nonlocal database_reading
        read_at, value = database_reading
        if value is None or time.monotonic() - read_at >= DATABASE_SIZE_SECONDS:
            value = await asyncio.to_thread(database_snapshot, runtime)
            database_reading = time.monotonic(), value
        return value

    async def drive_section(store):
        sampled_at = time.time()
        statistics: Callable[[], dict[str, Any]] | None = getattr(
            store, "statistics", None
        )
        drive = await asyncio.to_thread(statistics) if callable(statistics) else {}
        return {"drive": drive, "drive_sampled_at": sampled_at}

    async def cache_section(request, policy):
        runtime = get_runtime(request)
        cache = getattr(runtime, "media_cache", None)
        if cache is None:
            from tgdrive.media.media_reader import peek_media_cache

            cache = peek_media_cache(getattr(runtime, "pool", None))
        if cache is not None:
            cache.backfill_metadata(get_store(request), settings.storage_channel)
            return {"cache": await cache.snapshot()}
        return {
            "cache": {
                "policy": policy.cache_policy().as_dict(),
                "memory": {
                    "bytes": 0,
                    "max_bytes": policy.cache_memory_bytes,
                    "effective_max_bytes": 0,
                    "entries": 0,
                    "hits": 0,
                    "misses": 0,
                },
                "disk": {
                    "available": False,
                    "bytes": 0,
                    "max_bytes": policy.cache_disk_bytes,
                },
                "files": [],
                "file_counts": {"ready": 0, "partial": 0},
                "pending_writes": 0,
            }
        }

    async def server_section(request, sections):
        claims = capture_staging(getattr(get_runtime(request), "transfers", None))
        server, measured_staging = await asyncio.gather(
            asyncio.to_thread(system_snapshot, settings),
            asyncio.to_thread(measure_staging_claims, claims),
        )
        summary = server.pop("resource_summary")
        result = {}
        if "server" in sections:
            result["server"] = server | request.app.state.traffic.resources.snapshot()
            result["resource_summary"] = summary
        if "management_stats" in sections:
            result["management_stats"] = staging_and_disk_stats(
                settings,
                claims,
                disk_capacity=summary["storage"]["cache"],
                disk_sampled_at=summary["sampled_at"],
                measured_staging=measured_staging,
            )
        return result

    def newer(section, since):
        """Leave out live samples that the page already has."""
        if since is None or not isinstance(section.get("history"), list):
            return section
        section = section | {
            "history": [row for row in section["history"] if row["at"] > since]
        }
        if "accounts" in section:
            section["accounts"] = [
                account | {"requests": newer(account["requests"], since)}
                if account.get("requests")
                else account
                for account in section["accounts"]
            ]
        return section

    @app.get("/api/v1/performance", dependencies=admin)
    async def performance(
        request: Request,
        include: Annotated[str | None, Query(max_length=256)] = None,
        history_since: Annotated[float | None, Query(ge=0)] = None,
    ):
        """All readings, or only the sections named in ``include``."""
        sections = set(PERFORMANCE_SECTIONS)
        if include is not None:
            sections = {name.strip() for name in include.split(",") if name.strip()}
            choices = (*PERFORMANCE_SECTIONS, CACHE_USAGE)
            if not sections or sections - set(choices):
                raise HTTPException(422, "Choose from: " + ", ".join(choices))
        value = await service(request)
        runtime = get_runtime(request)
        pending = []
        if "drive" in sections:
            pending.append(drive_section(get_store(request)))
        if sections & {"cache", CACHE_USAGE}:
            pending.append(cache_section(request, value.value))
        if sections & {"server", "management_stats"}:
            pending.append(server_section(request, sections))
        if "database" in sections:

            async def database_section():
                return {"database": await database_size(runtime)}

            pending.append(database_section())
        result: dict[str, Any] = {}
        for part in await asyncio.gather(*pending):
            result |= part
        if "cache" in result and "cache" not in sections:
            result["cache"] = {
                key: value for key, value in result["cache"].items() if key != "files"
            }
        if "tuning" in sections:
            governor = getattr(runtime, "governor", None)
            result["tuning"] = governor.snapshot() if governor is not None else None
        if "telegram" in sections:
            snapshot = getattr(
                getattr(runtime, "pool", None), "performance_snapshot", None
            )
            result["telegram"] = snapshot() if callable(snapshot) else {}
        if "bandwidth" in sections:
            bandwidth = getattr(runtime, "bandwidth", None)
            result["bandwidth"] = bandwidth.snapshot() if bandwidth else None
        if "traffic" in sections:
            result["traffic"] = request.app.state.traffic.snapshot()
        if "diagnosis" in sections:
            result["diagnosis"] = request.app.state.traffic.diagnosis.snapshot()
        if "timings" in sections:
            result["timings"] = timings_snapshot(request.app.state, runtime)
        for name in ("telegram", "server", "traffic"):
            if name in result:
                result[name] = newer(result[name], history_since)
        return response(
            result
            | {
                "history_scope": (
                    "Last 5 minutes; sampled every 3 seconds; resets on restart."
                ),
                "reported_at": time.time(),
            }
        )

    @app.get("/api/v1/performance/history", dependencies=admin)
    async def performance_history(request: Request, start: float, end: float):
        from tgdrive.observability.telemetry_history import validate_range

        try:
            validate_range(start, end)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        try:
            result = await asyncio.to_thread(
                request.app.state.telemetry_history.query, start, end
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        except Exception:
            raise HTTPException(
                503, "Performance history is temporarily unavailable. Try again."
            ) from None
        return response(result)

import { describe, expect, it } from "vitest";
import {
    GIB,
    MIB,
    type HelperMemory,
    type PerformanceSnapshot,
} from "./performanceApi";
import {
    cacheReading,
    cpuPercent,
    currentLimit,
    databaseReading,
    helperStatus,
    hostDiskCheck,
    limitGroups,
    limitReason,
    memoryReading,
    technicalDetails,
    tuningNotice,
    uploadReading,
} from "./ServerTab";

const capacity = (
    configured = false,
    available = configured,
    headroom: number | null = 20 * GIB,
) => ({
    filesystem: {
        available: true,
        total_bytes: 60 * GIB,
        used_bytes: 38 * GIB,
        free_bytes: 22 * GIB,
    },
    backing: {
        configured,
        available,
        total_bytes: null,
        used_bytes: null,
        free_bytes: available ? 30 * GIB : null,
    },
    effective: {
        available: !configured || available,
        free_bytes: 22 * GIB,
        headroom_bytes: headroom,
    },
    scope: "filesystem",
});

function sample(changes: object = {}): PerformanceSnapshot {
    return {
        server: {
            at: 100,
            sampled_at: 98,
            stale_after_seconds: 15,
            memory: {},
            process_peak_rss_bytes: 300 * MIB,
            process_rss_bytes: 200 * MIB,
            cpu: { percent: 0, scope: "cgroup" },
            load_average: [],
            disk: {
                total_bytes: 60 * GIB,
                used_bytes: 38 * GIB,
                free_bytes: 22 * GIB,
            },
            staging_budget_bytes: 8 * GIB,
        },
        resource_summary: {
            sampled_at: 98,
            memory: {
                scope: "cgroup",
                source: "cgroup_v2",
                limit_bytes: 2 * GIB,
                cgroup_limit_bytes: 2 * GIB,
                limit_source: "cgroup_v2",
                used_bytes: 500 * MIB,
                available_bytes: GIB,
            },
            cpu: { scope: "cgroup", source: "cgroup_v2", capacity_cores: 1.6 },
            storage: { data: capacity(), cache: capacity() },
        },
        management_stats: {
            staging_budget_bytes: 8 * GIB,
            staging_reserved_bytes: 2 * GIB,
            free_disk_bytes: 22 * GIB,
        },
        cache: {
            scratch: {
                bytes: MIB,
                max_bytes: 2 * MIB,
                configured_max_bytes: 32 * MIB,
                peak_bytes: 2 * MIB,
                active_streams: 4,
                waiting_heads: 2,
            },
            memory: {
                bytes: 50 * MIB,
                max_bytes: 256 * MIB,
                effective_max_bytes: 216 * MIB,
                hits: 3,
                misses: 8,
            },
            disk: { available: true, bytes: GIB, max_bytes: 6 * GIB },
            file_counts: { ready: 1, partial: 3 },
            pending_writes: 0,
        },
        telegram: {
            active: 0,
            queued: 0,
            max_queue: 0,
            estimates: true,
            mean_activity_seconds: null,
            queue: [],
            accounts: [],
            history: [],
        },
        drive: { files: 0, folders: 0, total_bytes: 0 },
        ...changes,
    };
}

const uploads = (snapshot: PerformanceSnapshot, changes: object = {}) =>
    uploadReading({
        snapshot,
        snapshotCurrent: true,
        reservationsCurrent: true,
        resourcesCurrent: true,
        stagingDiskCurrent: true,
        maxFileSize: 6 * GIB,
        ...changes,
    });

describe("server cards", () => {
    it("tells an idle processor from one that was not measured", () => {
        const { server } = sample();
        expect(cpuPercent(server, true)).toBe(0);
        expect(cpuPercent(server, false)).toBeNull();
        expect(cpuPercent({ ...server, sampled_at: null }, true)).toBeNull();
        expect(cpuPercent({ ...server, sampled_at: 40 }, true)).toBeNull();
    });
    it("takes the memory cache out of the process that holds it", () => {
        expect(memoryReading(sample(), true, true)).toEqual({
            used: 500 * MIB,
            limit: 2 * GIB,
            parts: { process: 150 * MIB, cache: 50 * MIB, other: 300 * MIB },
        });
        expect(memoryReading(sample(), true, false).parts).toBeNull();
        expect(memoryReading(sample(), false, true).used).toBeNull();
    });
    it("does not call the size of the server a memory limit", () => {
        const snapshot = sample();
        Object.assign(snapshot.resource_summary!.memory, {
            cgroup_limit_bytes: null,
            environment_total_bytes: 8 * GIB,
        });
        expect(memoryReading(snapshot, true, true).limit).toBeNull();
        snapshot.resource_summary!.memory.scope = "host";
        expect(memoryReading(snapshot, true, true).limit).toBe(8 * GIB);
    });
    it("separates a cache that is off, new, paused and broken", () => {
        const { cache } = sample();
        const memory = (changes: object, scratch = cache.scratch) =>
            cacheReading(
                { ...cache, scratch, memory: { ...cache.memory, ...changes } },
                "memory",
                true,
            );
        const disk = (changes: object, scratch = cache.scratch) =>
            cacheReading(
                { ...cache, scratch, disk: { ...cache.disk, ...changes } },
                "disk",
                true,
            );
        expect(memory({}).used).toBe(50 * MIB);
        expect(memory({ max_bytes: 0 }).empty).toBe("Off");
        expect(memory({ effective_max_bytes: 0 }).empty).toBe("Paused");
        expect(disk({}).note).toBe("1 file ready, 3 in part");
        expect(disk({ max_bytes: 0, available: false }).empty).toBe("Off");
        expect(disk({ available: false })).toMatchObject({
            used: null,
            empty: "Not working",
            warn: true,
        });
        // Nothing was opened since the start, which is not a failure.
        const unused = cacheReading(
            {
                ...cache,
                scratch: undefined,
                disk: { available: false, bytes: 0, max_bytes: 6 * GIB },
            },
            "disk",
            true,
        );
        expect(unused).toMatchObject({ used: 0, total: 6 * GIB });
        expect(unused.warn).toBeUndefined();
        expect(cacheReading(cache, "disk", false).used).toBeNull();
    });
    it("says when upload space was not measured, and why uploads wait", () => {
        expect(uploads(sample())).toEqual({
            used: 2 * GIB,
            total: 8 * GIB,
            note: "Accepts files up to 6 GiB.",
        });
        const failed = sample();
        failed.management_stats!.staging_reserved_bytes = null;
        expect(uploads(failed)).toMatchObject({
            used: null,
            empty: "Not measured",
            warn: true,
        });
        expect(uploads(sample(), { reservationsCurrent: false })).toEqual({
            used: null,
            total: null,
            empty: "Waiting for a new reading",
        });
        const unchecked = sample();
        unchecked.management_stats!.disk_capacity = capacity(true, false, null);
        expect(uploads(unchecked).note).toContain("gave no answer");
        const full = sample();
        full.management_stats!.disk_capacity = capacity(false, false, 0);
        expect(uploads(full).note).toContain("disk is full");
    });
    it("leaves out a database size that nobody reported", () => {
        expect(databaseReading(null, true).used).toBeNull();
        const database = {
            used_bytes: 10 * MIB,
            index_bytes: 4 * MIB,
            objects: 5,
            volume_total_bytes: 0,
        };
        expect(databaseReading(database, true)).toEqual({
            used: 10 * MIB,
            total: null,
            note: "4 MiB of it is indexes.",
        });
        expect(databaseReading(database, false).used).toBeNull();
    });
});

describe("chosen limits", () => {
    const helpers: HelperMemory = {
        running: 1,
        waiting: 2,
        waiting_for: "memory",
        reserved_bytes: 256 * MIB,
        budget_bytes: 640 * MIB,
    };
    const tuning = {
        running: true,
        values: { cache_memory_bytes: 216 * MIB, preload_max_jobs: 1 },
        reasons: {
            cache_memory_bytes: "25% of available memory (0.21 GiB)",
            preload_max_jobs: "startup ceiling (1)",
        },
    };
    it("names what holds work back and who waits", () => {
        expect(currentLimit([])).toBe("Nothing is held back");
        expect(currentLimit(["cpu", "memory", "new_code"])).toBe(
            "Held back by CPU, free memory, new_code",
        );
        expect(helperStatus(helpers)).toBe(
            "1 running, 2 waiting for free memory",
        );
        expect(
            helperStatus({ ...helpers, waiting: 1, waiting_for: "helpers" }),
        ).toBe("1 running, 1 waiting for their turn");
        expect(helperStatus({ ...helpers, waiting: 0 })).toBe("1 running");
    });
    it("gives a reason only where it helps", () => {
        expect(limitReason("startup ceiling (4)")).toBeNull();
        expect(limitReason(undefined)).toBeNull();
        expect(limitReason("owner ceiling (2.00 GiB)")).toBe("Your limit");
        expect(limitReason("a new reason (3)")).toBe("a new reason");
    });
    it("shows only what the server reported", () => {
        expect(limitGroups(tuning)).toEqual([
            {
                title: "Cache",
                limits: [
                    {
                        label: "Memory cache",
                        value: "216 MiB",
                        why: "A quarter of the free memory",
                    },
                ],
            },
            {
                title: "Work at the same time",
                limits: [{ label: "Preloads", value: "1", why: null }],
            },
        ]);
        const [server] = limitGroups({
            ...tuning,
            helpers,
            server: { cores: 1.5, memory_bytes: 4 * GIB, memory_shared: true },
        });
        expect(server!.limits.map(({ value }) => value)).toEqual([
            "1.5 cores",
            "4 GiB",
            "640 MiB",
        ]);
    });
    it("says when the values are old, an example or paused", () => {
        expect(tuningNotice(tuning, true)).toBeNull();
        expect(tuningNotice(tuning, false)?.label).toBe("Last known values");
        expect(tuningNotice({ ...tuning, example: true }, true)?.label).toBe(
            "Example values",
        );
        expect(tuningNotice({ ...tuning, running: false }, true)?.label).toBe(
            "Paused",
        );
    });
});

describe("technical details", () => {
    const labels = (snapshot: PerformanceSnapshot, current = true) =>
        technicalDetails({
            snapshot,
            snapshotCurrent: current,
            resourcesCurrent: current,
            stagingDiskCurrent: current,
        }).flatMap(({ facts }) => facts);
    it("treats the host disk check as optional until it is set up", () => {
        const snapshot = sample();
        expect(hostDiskCheck(snapshot, true)).toBe("Not set up (optional)");
        expect(hostDiskCheck(snapshot, false)).toBeNull();
        snapshot.resource_summary!.storage.data = capacity(true, true);
        expect(hostDiskCheck(snapshot, true)).toBe("Working");
        snapshot.resource_summary!.storage.data = capacity(true, false, null);
        expect(hostDiskCheck(snapshot, true)).toBe("No answer");
    });
    it("shows the stream memory of this server, not the configured size", () => {
        expect(labels(sample())).toContainEqual({
            label: "Stream buffers",
            value: "1 MiB of 2 MiB",
            detail: "4 streams, 2 waiting for memory",
        });
    });
    it("leaves out every reading that is missing or old", () => {
        const facts = labels(sample());
        expect(facts.some(({ value }) => /unavailable|—/i.test(value))).toBe(
            false,
        );
        expect(facts.map(({ label }) => label)).not.toContain(
            "Free on the system",
        );
        expect(labels(sample(), false)).toEqual([]);
    });
});

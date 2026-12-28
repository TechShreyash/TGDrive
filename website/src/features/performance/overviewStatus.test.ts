import { describe, expect, it, vi } from "vitest";
import { diskReading } from "./diskReading";
import { overviewStatus } from "./overviewStatus";
import { GIB, type PerformanceSnapshot } from "./performanceApi";

type Changes = {
    telegram?: Partial<PerformanceSnapshot["telegram"]>;
    disk?: Partial<PerformanceSnapshot["server"]["disk"]>;
    extra?: Partial<PerformanceSnapshot>;
};
const capacity = (
    backing: { configured: boolean; available: boolean },
    headroom: number | null = 20 * GIB,
) => ({
    filesystem: {
        available: true,
        total_bytes: 60 * GIB,
        used_bytes: 30 * GIB,
        free_bytes: 30 * GIB,
    },
    backing: {
        ...backing,
        total_bytes: null,
        used_bytes: null,
        free_bytes: null,
    },
    effective: {
        available: !backing.configured || backing.available,
        total_bytes: 40 * GIB,
        free_bytes: 12 * GIB,
        headroom_bytes: headroom,
    },
    scope: "container",
});
function snapshot({ telegram, disk, extra }: Changes = {}) {
    return {
        telegram: { accounts: [], queued: 0, ...telegram },
        server: {
            disk: {
                total_bytes: 60 * GIB,
                free_bytes: 30 * GIB,
                used_bytes: 30 * GIB,
                capacity: capacity({ configured: false, available: false }),
                ...disk,
            },
        },
        ...extra,
    } as unknown as PerformanceSnapshot;
}
const account = (cooldown: number, queued = 0) => ({
    name: "Bot",
    kind: "bot",
    uploads: 0,
    downloads: 0,
    combined_limit: 3,
    cooldown_seconds: cooldown,
    requests: { queued },
});
const status = (
    value: PerformanceSnapshot,
    transfers = { active: 0, queued: 0, attention: 0 },
    fresh = true,
) =>
    overviewStatus({
        snapshot: value,
        transfers,
        current: fresh,
        resourcesCurrent: fresh,
        diagnosisCurrent: fresh,
        onAccounts: vi.fn(),
        onServer: vi.fn(),
    });

describe("what the owner should know now", () => {
    it("says that all is well only with current readings", () => {
        expect(status(snapshot())).toMatchObject([
            { id: "ready", tone: "ok", title: "Everything is running well" },
        ]);
        expect(status(snapshot(), undefined, false)).toMatchObject([
            { id: "stale", tone: "quiet" },
        ]);
    });

    it("puts a problem first and running transfers before waits", () => {
        const waiting = snapshot({
            telegram: { queued: 2, accounts: [account(12)] as never },
        });
        expect(
            status(waiting, { active: 4, queued: 0, attention: 1 }),
        ).toMatchObject([
            {
                id: "transfers",
                tone: "warn",
                title: "1 transfer needs attention",
                detail: "4 running",
            },
            {
                id: "telegram",
                tone: "warn",
                detail: "2 operations queued, 1 account paused by Telegram",
            },
        ]);
        expect(
            status(waiting, { active: 1, queued: 3, attention: 0 }).map(
                ({ title }) => title,
            ),
        ).toEqual(["1 transfer in progress", "Waiting for Telegram"]);
    });

    it("does not report a pause that holds nothing back", () => {
        const idle = snapshot({
            telegram: { accounts: [account(12)] as never },
        });
        expect(status(idle)).toMatchObject([{ id: "ready" }]);
    });

    it("names a full disk and a disk check without an answer", () => {
        const plain = { configured: false, available: false };
        expect(
            status(snapshot({ disk: { capacity: capacity(plain, 0) } })),
        ).toMatchObject([{ id: "disk", title: "The server disk is full" }]);
        const failed = { configured: true, available: false };
        expect(
            status(snapshot({ disk: { capacity: capacity(failed) } })),
        ).toMatchObject([
            { id: "disk", title: "The disk check gave no answer" },
        ]);
    });

    it("shows a wait of an unknown kind without guessing its reason", () => {
        const diagnosis = {
            constraints: [
                { code: "new_wait", certainty: "observed", evidence: [] },
                { code: "guess", certainty: "possible", evidence: [] },
            ],
        };
        expect(
            status(snapshot({ extra: { diagnosis } as never })),
        ).toMatchObject([
            {
                id: "other",
                detail: "The latest reading did not show what for.",
            },
        ]);
    });
});

describe("the disk reading", () => {
    it("uses the filesystem when no disk check is configured", () => {
        expect(diskReading(snapshot(), true)).toEqual({
            free: 30 * GIB,
            total: 60 * GIB,
            headroom: 20 * GIB,
            checkFailed: false,
        });
    });
    it("trusts a configured check, and never the filesystem in its place", () => {
        const answered = { configured: true, available: true };
        const failed = { configured: true, available: false };
        expect(
            diskReading(
                snapshot({ disk: { capacity: capacity(answered) } }),
                true,
            ),
        ).toMatchObject({ free: 12 * GIB, total: 40 * GIB });
        expect(
            diskReading(
                snapshot({ disk: { capacity: capacity(failed) } }),
                true,
            ),
        ).toEqual({
            free: null,
            total: null,
            headroom: null,
            checkFailed: true,
        });
    });
    it("keeps an old or missing reading empty instead of zero", () => {
        expect(diskReading(snapshot(), false).free).toBeNull();
        expect(
            diskReading(snapshot({ disk: { available: false } }), true).free,
        ).toBeNull();
    });
});

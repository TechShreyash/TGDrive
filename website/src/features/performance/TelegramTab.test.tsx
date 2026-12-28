import { describe, expect, it } from "vitest";
import type { AccountPerformance, PerformanceSnapshot } from "./performanceApi";
import {
    accountFacts,
    accountState,
    loadCeiling,
    queueWait,
    recentSamples,
    telegramStatus,
    telegramTotals,
} from "./TelegramTab";

const account = (changes: object = {}): AccountPerformance => ({
    name: "Bot",
    kind: "bot",
    uploads: 0,
    downloads: 0,
    combined_limit: 3,
    cooldown_seconds: 0,
    requests: {
        active: 0,
        queued: 0,
        configured_limit: 8,
        effective_limit: 8,
        configured_parts_per_second: 48,
        effective_parts_per_second: 48,
        floods: 0,
        failed: 0,
        completed: 0,
        bytes: 0,
    },
    ...changes,
});
const telegram = (
    accounts: AccountPerformance[],
    changes: object = {},
): PerformanceSnapshot["telegram"] => ({
    active: 0,
    queued: 0,
    max_queue: 100,
    estimates: true,
    mean_activity_seconds: null,
    queue: [],
    accounts,
    history: [],
    ...changes,
});
const paused = account({ cooldown_seconds: 11.2 });

describe("Telegram accounts", () => {
    it("never calls an account ready without a connection", () => {
        const offline = account({ connected: false, cooldown_seconds: 5 });
        expect(accountState(offline, true).label).toBe("Not connected");
        expect(
            telegramStatus(
                telegram([offline, account({ connected: true })]),
                true,
            ),
        ).toMatchObject([
            {
                id: "offline",
                tone: "warn",
                title: "1 of 2 accounts not connected",
            },
        ]);
        expect(telegramStatus(telegram([offline]), true)[0]?.title).toBe(
            "Telegram is not connected",
        );
    });
    it("names the state of one account", () => {
        expect(accountState(account(), true).label).toBe("Ready");
        expect(accountState(account({ uploads: 1 }), true).label).toBe(
            "Working",
        );
        expect(accountState(paused, true).label).toBe("Paused, about 12 s");
        const requests = { ...account().requests, cooldown_seconds: 4000 };
        expect(accountState(account({ requests }), true).label).toBe(
            "Paused, about 2 hr",
        );
        expect(accountState(account({ requests: null }), true).state).toBe(
            "unknown",
        );
        expect(accountState(account(), false).label).toBe("Last known");
    });
    it("puts what needs attention before everything else", () => {
        const titles = (...from: Parameters<typeof telegramStatus>) =>
            telegramStatus(...from).map(({ title }) => title);
        expect(titles(telegram([account()]), true)).toEqual([
            "Telegram is ready",
        ]);
        expect(titles(telegram([account({ uploads: 1 })]), true)).toEqual([
            "Telegram is working well",
        ]);
        expect(
            titles(telegram([account(), paused], { queued: 90 }), true),
        ).toEqual([
            "Telegram paused 1 of 2 accounts",
            "The waiting line is nearly full",
        ]);
        expect(titles(telegram([paused, paused]), true)).toEqual([
            "Telegram paused all accounts",
        ]);
        expect(titles(telegram([]), true)).toEqual([
            "No Telegram account is connected",
        ]);
        expect(titles(telegram([account()]), false)).toEqual([
            "Waiting for a new reading",
        ]);
    });
    it("counts failed requests without calling them a problem now", () => {
        const requests = { ...account().requests, failed: 2 };
        const [status] = telegramStatus(
            telegram([account({ requests })]),
            true,
        );
        expect(status).toMatchObject({ tone: "ok" });
        expect(status!.detail).toContain("2 requests failed");
    });
    it("adds up the accounts, and nothing from an old reading", () => {
        const from = telegram(
            [account({ uploads: 2 }), paused, account({ downloads: 1 })],
            { queued: 4 },
        );
        expect(telegramTotals(from, true)).toEqual({
            accounts: 3,
            ready: 2,
            uploading: 2,
            downloading: 1,
            places: 9,
            waiting: 4,
        });
        expect(telegramTotals(from, false)).toBeNull();
    });
    it("leaves out request numbers that were not read", () => {
        expect(accountFacts(account({ requests: null }))).toEqual([
            { label: "Type", value: "Storage bot" },
        ]);
        const name = "Photos_and_family_videos_archive";
        expect(accountFacts(account({ name }))[0]!.value).toBe(name);
        expect(accountFacts(account({ kind: "user" }))[0]!.value).toBe(
            "Premium account",
        );
    });
});

describe("Telegram load", () => {
    it("does not turn a missing estimate into a promise", () => {
        expect(queueWait(null)).toBeNull();
        expect(queueWait(Number.NaN)).toBeNull();
        expect(queueWait(0)).toBe("less than 1 s");
        expect(queueWait(61)).toBe("about 2 min");
    });
    it("keeps the chart within a recent continuous window", () => {
        const history = [{ at: 1 }, { at: 4 }, { at: 400 }, { at: 403 }];
        expect(recentSamples(history)).toEqual([{ at: 400 }, { at: 403 }]);
        expect(recentSamples([{ at: 0 }, { at: 300 }, { at: 301 }])).toEqual([
            { at: 300 },
            { at: 301 },
        ]);
    });
    it("gives the chart a whole number at the top and in the middle", () => {
        const at = (active: number, queued = 0) => [{ at: 1, active, queued }];
        expect(loadCeiling([])).toBe(4);
        expect(loadCeiling(at(1))).toBe(4);
        expect(loadCeiling(at(5))).toBe(6);
        expect(loadCeiling(at(2, 11))).toBe(12);
    });
});

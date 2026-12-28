import { describe, expect, it } from "vitest";
import {
    performanceDraft,
    type PerformanceDraft,
    type PerformancePreferences,
} from "./performanceApi";
import { settingChanges } from "./settingChanges";

const saved: PerformancePreferences = {
    revision: '"1"',
    timezone: "UTC",
    auto_preload: true,
    max_concurrent_transfers: null,
    upload_split_mib: 2000,
    cache_ttl_seconds: 86400,
    stream_memory_limit_bytes: null,
    upload_limit_bytes_per_second: null,
    download_limit_bytes_per_second: 2_500_000,
    cache_disk_limit_bytes: null,
    cache_memory_limit_bytes: null,
    staging_limit_bytes: null,
    protected_free_bytes: null,
};
const edit = (change: Partial<PerformanceDraft>) => ({
    ...performanceDraft(saved),
    ...change,
});
const lines = (...input: Parameters<typeof settingChanges>) =>
    settingChanges(...input).map(
        ({ label, from, to }) => `${label}: ${from} → ${to}`,
    );

describe("settingChanges", () => {
    it("names each change of this section with its old and new value", () => {
        const draft = edit({
            auto_preload: false,
            cache_ttl_seconds: "48",
            cache_disk_limit_bytes: { mode: "custom", value: "2.5" },
            protected_free_bytes: { mode: "none", value: "" },
            download_limit_bytes_per_second: { mode: "unlimited", value: "" },
        });
        expect(lines(draft, saved, "cache")).toEqual([
            "Preload during playback: On → Off",
            "Disk cache retention: 24 hours → 2 days",
            "Media disk cache: Automatic → 2.5 GiB",
            "Keep disk space free: Automatic → No extra reserve",
        ]);
        expect(lines(draft, saved, "transfers")).toEqual([
            "Download to server: 20 Mbps → Unlimited",
        ]);
        expect(lines(draft, saved, "regional")).toEqual([]);
        expect(lines(draft, saved, "webdav")).toEqual([]);
    });

    it("reports nothing when a value only looks different", () => {
        expect(
            settingChanges(edit({ timezone: " UTC " }), saved, "regional"),
        ).toEqual([]);
    });

    it("says why a value cannot be saved", () => {
        const [split] = settingChanges(
            edit({ upload_split_mib: "" }),
            saved,
            "transfers",
        );
        expect(split).toMatchObject({
            key: "upload_split_mib",
            to: "no value",
            error: "File split size (MiB) must be a whole number between 0 and 2000.",
        });
        expect(
            settingChanges(edit({ timezone: "Mars/Base" }), saved, "regional"),
        ).toMatchObject([{ error: expect.stringContaining("valid timezone") }]);
    });
});

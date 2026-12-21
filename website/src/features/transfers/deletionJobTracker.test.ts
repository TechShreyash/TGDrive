import { describe, expect, it, vi } from "vitest";
import type { Job } from "../../shared/types";
import { DeletionJobTracker } from "./deletionJobTracker";

function deleteJob(overrides: Partial<Job> = {}): Job {
    return {
        id: "del-1",
        name: "old.zip",
        kind: "delete",
        status: "queued",
        phase: "queued",
        current: 0,
        total: 0,
        ...overrides,
    };
}

describe("DeletionJobTracker", () => {
    it("tracks queued deletions, dismisses completed notices, and reports active state", () => {
        const onChange = vi.fn();
        const onRefresh = vi.fn();
        const tracker = new DeletionJobTracker({
            api: { retryJob: vi.fn() },
            onChange,
            onRefresh,
        });

        tracker.track([{ id: "del-1", name: "a.txt" }]);
        expect(tracker.hasActive()).toBe(true);
        expect(tracker.snapshot().jobs).toHaveLength(1);
        expect(onChange).toHaveBeenCalledTimes(1);
        expect(onRefresh).toHaveBeenCalledTimes(1);

        const version = tracker.captureVersion();
        tracker.reconcilePolledJobs(
            [deleteJob({ id: "del-1", status: "completed", phase: "done" })],
            version,
        );
        expect(tracker.hasActive()).toBe(false);
        expect(tracker.snapshot().completed).toBe(1);

        tracker.dismiss();
        expect(tracker.snapshot().completed).toBe(0);
    });

    it("keeps newer optimistic deletion updates over stale polled responses", () => {
        const tracker = new DeletionJobTracker({
            api: { retryJob: vi.fn() },
            onChange: vi.fn(),
            onRefresh: vi.fn(),
        });

        const staleVersion = tracker.captureVersion();
        tracker.track([{ id: "del-2", name: "b.txt" }]);

        tracker.reconcilePolledJobs(
            [deleteJob({ id: "del-2", status: "error", phase: "failed" })],
            staleVersion,
        );
        expect(tracker.snapshot().jobs[0]?.status).toBe("queued");
    });

    it("sets poll error only while active deletions remain", () => {
        const tracker = new DeletionJobTracker({
            api: { retryJob: vi.fn() },
            onChange: vi.fn(),
            onRefresh: vi.fn(),
        });

        tracker.recordPollError();
        expect(tracker.snapshot().error).toBe("");

        tracker.track([{ id: "del-3", name: "c.txt" }]);
        tracker.recordPollError();
        expect(tracker.snapshot().error).toMatch(/deletion progress/i);
    });
});

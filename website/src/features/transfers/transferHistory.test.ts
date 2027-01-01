import { describe, expect, it } from "vitest";
import {
    hasNewWaitingUpload,
    matchHistoryTasks,
    mergeHistory,
    visibleHistory,
    waitingUploadKeys,
} from "./transferHistory";
import { canCancelTransfer, fromJob, type Transfer } from "./transfers";
import type { Job } from "../../shared/types";
import { folderUploadLocationLabel, transferStatus } from "./transferTasks";

function local(change: Partial<Transfer> = {}): Transfer {
    return {
        key: "local",
        initiatedHere: true,
        name: "file.bin",
        size: 100,
        total: 100,
        current: 0,
        lastModified: 0,
        destination: "/",
        state: "queued",
        phase: "Waiting",
        folderUpload: change.relativePath
            ? {
                  id: change.batchId || "folder",
                  name: "Folder",
                  root_path: "/folder",
                  created_at: 1,
              }
            : undefined,
        ...change,
    };
}
function job(change: Partial<Job> = {}): Job {
    return {
        id: "server",
        name: "old.bin",
        kind: "upload",
        status: "completed",
        phase: "completed",
        total: 100,
        current: 100,
        created_at: 1000,
        finished_at: 1100,
        ...change,
    };
}
describe("uploads that stop while the history loads", () => {
    it("asks for the history again when the tab with the file closed after the request", () => {
        const row = local({ state: "receiving", sentElsewhere: true });
        const requested = waitingUploadKeys([row]);
        expect(hasNewWaitingUpload([row], requested)).toBe(false);
        // The transfer list changes its rows in place before it publishes them.
        Object.assign(row, { state: "awaiting_file", sentElsewhere: false });
        expect(hasNewWaitingUpload([row], requested)).toBe(true);
        expect(hasNewWaitingUpload([row], waitingUploadKeys([row]))).toBe(
            false,
        );
    });
    it("counts saved uploads that arrive late, but no finished ones", () => {
        const requested = waitingUploadKeys([]);
        for (const change of [
            { state: "completed", jobId: "job" },
            { state: "cancelled" },
            { state: "queued" },
        ] as const)
            expect(hasNewWaitingUpload([local(change)], requested)).toBe(false);
        const waiting = local({ state: "awaiting_file" });
        expect(hasNewWaitingUpload([waiting], requested)).toBe(true);
    });
});
describe("history merged with live browser work", () => {
    it("keeps live running and queued batches above every finished filter", () => {
        const active = local({ key: "active", state: "receiving" });
        const queued = local({ key: "queued", state: "queued" });
        const rows = visibleHistory(
            [job(), job({ id: "failure", status: "error" })],
            [active, queued],
            "error",
            true,
        );
        expect(rows.map((row) => row.jobId || row.key).sort()).toEqual([
            "active",
            "failure",
            "queued",
        ]);
    });
    it("does not prepend unrelated recent completions to an older cursor page", () => {
        const rows = visibleHistory(
            [job({ id: "older" })],
            [
                local({ key: "recent", state: "completed" }),
                local({ key: "live", state: "receiving" }),
            ],
            "all",
            false,
        );
        expect(rows.map((row) => row.jobId || row.key).sort()).toEqual([
            "live",
            "older",
        ]);
    });
    it("keeps a completed bot import visible while its copy needs cleanup", () => {
        const cleanup = local({
            jobId: "relay",
            state: "completed",
            stage: "completed",
            botIntakeCleanupPending: true,
            phase: "File saved · temporary copy cleanup pending",
        });
        expect(visibleHistory([], [cleanup], "all", false)).toEqual([cleanup]);
        const saved = job({ bot_intake_cleanup_pending: true });
        expect(mergeHistory([saved], [], "completed")[0]).toMatchObject({
            state: "completed",
            stage: "completed",
            phase: cleanup.phase,
        });
        expect(mergeHistory([saved], [], "error")).toEqual([]);
        const refreshed = { ...cleanup, ...fromJob(job({ id: "relay" })) };
        expect(
            mergeHistory([], [refreshed], "completed", "selected")[0]?.phase,
        ).toBe("Upload completed");
    });
    it("keeps the first server page bounded when older job-backed completions remain locally", () => {
        const rows = visibleHistory(
            [job({ id: "newest" })],
            [
                local({
                    key: "old-local",
                    jobId: "archived-older",
                    state: "completed",
                }),
                local({ key: "receipt", state: "error" }),
            ],
            "all",
            true,
        );
        expect(rows.map((row) => row.jobId || row.key).sort()).toEqual([
            "newest",
            "receipt",
        ]);
    });
    it("preserves completed siblings inside a live folder on older pages", () => {
        const rows = visibleHistory(
            [job({ id: "older" })],
            [
                local({
                    key: "live",
                    batchId: "folder",
                    relativePath: "Folder/live.bin",
                    state: "receiving",
                }),
                local({
                    key: "sibling",
                    batchId: "folder",
                    relativePath: "Folder/sibling.bin",
                    state: "completed",
                }),
                local({ key: "unrelated", state: "completed" }),
            ],
            "all",
            false,
        );
        expect(rows.map((row) => row.jobId || row.key).sort()).toEqual([
            "live",
            "older",
            "sibling",
        ]);
    });
    it("keeps cleared server records and unfinished browser-only transfers visible", () => {
        const rows = mergeHistory([job()], [local()], "all");
        expect(rows).toHaveLength(2);
        const past = rows.find((item) => item.jobId === "server")!;
        expect(past.state).toBe("completed");
        expect(past.phase).toBe("Upload completed");
        expect(past.historyOnly).toBe(true);
        expect(canCancelTransfer(past)).toBe(false);
        expect(mergeHistory([job()], [], "completed")).toHaveLength(1);
    });
    it("uses current retry/progress state without duplicating a history entry", () => {
        const current = local({
            jobId: "server",
            state: "uploading",
            stage: "uploading",
            current: 40,
        });
        const rows = mergeHistory(
            [job({ status: "error" })],
            [current],
            "running",
        );
        expect(rows).toHaveLength(1);
        expect(rows[0]).toBe(current);
        expect(
            mergeHistory([job({ status: "error" })], [current], "error"),
        ).toEqual([]);
    });
    it("does not show old actions after history observes a newer outcome", () => {
        const liveFailure = {
            ...local({ jobId: "server" }),
            ...fromJob(job({ status: "error", phase: "error", updated_at: 1 })),
        };
        const [finished] = visibleHistory(
            [job({ updated_at: 2 })],
            [liveFailure],
            "all",
            true,
        );

        if (!finished) throw new Error("Expected finished row");
        expect(finished).toMatchObject({
            key: liveFailure.key,
            state: "completed",
        });
        expect(canCancelTransfer(finished)).toBe(false);
    });
    it("keeps an interrupted server receipt above a stale local transfer", () => {
        const rows = mergeHistory(
            [
                job({
                    status: "error",
                    phase: "interrupted",
                    interrupted_upload_recovery: "start_again",
                }),
            ],
            [local({ uploadId: "server", state: "receiving" })],
            "error",
        );
        expect(rows).toHaveLength(1);
        expect(rows[0]).toMatchObject({
            jobId: "server",
            state: "error",
            phase: "Failed · interrupted by restart",
            historyOnly: true,
        });
    });
    it("distinguishes browser/server queue, active work, failures and cancellations", () => {
        expect(transferStatus(local())).toBe("queued");
        expect(transferStatus(local({ state: "receiving" }))).toBe("running");
        expect(
            transferStatus(
                local({ state: "uploading", serverStatus: "queued" }),
            ),
        ).toBe("queued");
        expect(transferStatus(local({ state: "cancelling" }))).toBe("running");
        expect(transferStatus(local({ state: "awaiting_file" }))).toBe("error");
        expect(transferStatus(local({ state: "cancelled" }))).toBe("cancelled");
        expect(mergeHistory([job({ kind: "delete" })], [], "all")).toEqual([]);
    });
});

it("retains the current catalog destination when live progress replaces history", () => {
    const location = {
        available: true,
        folder_path: "/moved",
        folder_label: "My Files / Saved",
        item_id: "exact",
    };
    const rows = mergeHistory(
        [job({ location })],
        [local({ jobId: "server", state: "completed" })],
        "all",
    );
    expect(rows).toHaveLength(1);
    expect(rows[0]?.location).toEqual(location);
});

it("shows the prepared root when a destination's depth changed", () => {
    const folderUpload = {
        id: "the-preparation",
        name: "Photos",
        root_path: "/current/photos",
        created_at: 123,
    };
    const destination = "/current/photos/b";
    const [row] = mergeHistory(
        [
            job({
                destination: "/previous/photos/a/b",
                folder_upload: folderUpload,
                location: {
                    available: true,
                    folder_path: destination,
                    folder_label: "My Files / Current / Photos / B",
                },
            }),
        ],
        [
            local({
                jobId: "server",
                state: "completed",
                relativePath: "Photos/A/B/file.bin",
                destination: "/previous/photos/a/b",
                folderUpload: {
                    ...folderUpload,
                    root_path: "/previous/photos",
                },
            }),
        ],
        "completed",
    );
    if (!row) throw new Error("Expected row");
    expect(row.destination).toBe(destination);
    expect(row.folderUpload).toEqual(folderUpload);
    expect(row.relativePath).toBe("Photos/A/B/file.bin");
    expect(folderUploadLocationLabel(row)).toBe("My Files / Current / Photos");
});

it("filters whole folders instead of extracting matching children into duplicate groups", () => {
    const items = [
        local({
            key: "one",
            batchId: "folder",
            relativePath: "Folder/one.bin",
            state: "uploading",
            stage: "uploading",
        }),
        local({
            key: "two",
            batchId: "folder",
            relativePath: "Folder/two.bin",
            state: "queued",
        }),
        local({
            key: "three",
            batchId: "folder",
            relativePath: "Folder/three.bin",
            state: "completed",
        }),
    ];
    expect(mergeHistory([], items, "running")).toHaveLength(3);
    expect(mergeHistory([], items, "completed")).toEqual([]);
    expect(mergeHistory([], items, "queued")).toEqual([]);
    const waiting = items.map((item) =>
        item.key === "one" ? { ...item, state: "queued" as const } : item,
    );
    expect(mergeHistory([], waiting, "running")).toHaveLength(3);
    expect(mergeHistory([], waiting, "queued")).toEqual([]);
    expect(mergeHistory([], waiting, "completed")).toEqual([]);
    const finished = items.map((item) => ({
        ...item,
        state: "completed" as const,
    }));
    expect(mergeHistory([], finished, "completed")).toHaveLength(3);
});

it("matches webdav and app password name in transfer history search", () => {
    const items = [
        local({
            key: "dav-1",
            name: "photo.jpg",
            webdav: { passwordName: "Rclone Backup" },
        }),
        local({
            key: "dav-legacy",
            name: "old.bin",
            webdav: { passwordName: null },
        }),
        local({ key: "browser-1", name: "notes.txt" }),
    ];
    expect(matchHistoryTasks(items, "webdav").map((item) => item.key)).toEqual([
        "dav-1",
        "dav-legacy",
    ]);
    expect(matchHistoryTasks(items, "rclone").map((item) => item.key)).toEqual([
        "dav-1",
    ]);
});

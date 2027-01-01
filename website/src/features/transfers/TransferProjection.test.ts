import { describe, expect, it } from "vitest";
import { fromJob, type Transfer } from "./transfers";
import { summarizeBatches } from "./transferBatches";
import {
    isPrecheckingSource,
    isSourceWaiting,
    isWaitingStage,
    normalizeStage,
    projectBatch,
    projectBatchStatus,
    projectCollapsedSummary,
    projectPanelGroups,
    projectProgressStages,
    projectTransferMetrics,
    projectTransferRow,
    stageGroupDescriptor,
    stageStateOf,
    waitReasonOf,
} from "./TransferProjection";

function transfer(overrides: Partial<Transfer> = {}): Transfer {
    return {
        key: "t1",
        name: "clip.mp4",
        size: 1000,
        total: 1000,
        current: 500,
        lastModified: 0,
        destination: "/",
        state: "uploading",
        phase: "Arbitrary localized status copy",
        ...overrides,
    };
}

const folderUpload = {
    id: "folder",
    name: "Pictures",
    root_path: "/Pictures",
    created_at: 1,
};

describe("TransferProjection", () => {
    it("labels device upload stages with unified Uploading from device wording", () => {
        const receiving = transfer({
            state: "receiving",
            stage: "sending",
            phase: "Arbitrary device phase",
        });
        expect(stageGroupDescriptor(receiving).label).toBe(
            "Uploading from device",
        );
    });

    it("derives waiting solely from structural fields, never English phase prose", () => {
        const proseOnlyActive = transfer({
            stageKind: "upload",
            stageState: "active",
            stagePhase: "uploading",
            isWaiting: false,
            phase: "Waiting for something unrelated · Connection interrupted · Queued",
        });
        expect(isWaitingStage(proseOnlyActive)).toBe(false);
        expect(stageStateOf(proseOnlyActive)).toBe("active");

        const structuralWaiting = transfer({
            stageKind: "url_import",
            stageState: "waiting",
            stagePhase: "custom_wait",
            waitReason: "staging_space",
            isWaiting: true,
            phase: "Working on it",
        });
        expect(isWaitingStage(structuralWaiting)).toBe(true);
        expect(waitReasonOf(structuralWaiting)).toBe("staging_space");
    });

    it("detects prechecking and source waiting from structural fields without matching phase strings", () => {
        const checking = transfer({
            kind: "remote",
            stageKind: "url_import",
            stageState: "active",
            stagePhase: "checking_source",
            isWaiting: false,
            startedAt: 1000,
            phase: "Completely custom localized precheck text",
        });
        expect(isPrecheckingSource(checking)).toBe(true);
        expect(isSourceWaiting(checking, 5999)).toBe(false);
        expect(isSourceWaiting(checking, 6000)).toBe(true);

        const waitingQueue = transfer({
            kind: "remote",
            stageKind: "url_import",
            stageState: "waiting",
            stagePhase: "checking_source",
            waitReason: "source_queue",
            isWaiting: true,
            startedAt: 1000,
            phase: "Checking source…",
        });
        expect(isPrecheckingSource(waitingQueue)).toBe(false);
        expect(isSourceWaiting(waitingQueue, 20000)).toBe(false);
    });

    it("keeps Retry in Xs visible and hides precheck spinner during source_retry_wait", () => {
        const retryingSource = transfer({
            kind: "remote",
            stageKind: "url_import",
            stageState: "waiting",
            stagePhase: "source_retry_wait",
            waitReason: "retry_backoff",
            isWaiting: true,
            retryAt: 30,
            startedAt: 1000,
        });
        expect(isPrecheckingSource(retryingSource)).toBe(false);
        const row = projectTransferRow(retryingSource, 10000, {
            deviceStage: false,
            hasOnLocate: false,
        });
        expect(row.checkingSource).toBe(false);
        expect(row.waiting).toBe(true);
        expect(projectTransferMetrics(retryingSource, 10000).retryIn).toBe(20);
    });

    it("counts down to the next try of a torrent without peers", () => {
        const waiting = {
            id: "t1",
            status: "queued",
            phase: "source_retry_wait",
            kind: "torrent",
            current: 0,
            total: 1000,
            retry_at: Date.now() / 1000 + 890,
            source_attempt: 1,
        };
        const stalled = fromJob({ ...waiting, source_stalled: true });
        // The server sends only changes, so the row itself counts down.
        expect(stalled.phase).toBe(
            "No peers are sending data · retrying automatically",
        );
        const row = transfer({ kind: "torrent", ...stalled });
        const { retryIn } = projectTransferMetrics(row, Date.now() + 60_000);
        expect(retryIn).toBeGreaterThan(820);
        expect(retryIn).toBeLessThanOrEqual(831);
        expect(fromJob(waiting).phase).toContain("Source interrupted");
    });

    it("clears stale structural stage fields when applying a partial job snapshot", () => {
        const previous = transfer({
            jobId: "j1",
            state: "uploading",
            stageKind: "url_import",
            stageState: "waiting",
            stagePhase: "source_retry_wait",
            waitReason: "retry_backoff",
            workspaceKind: null,
            isWaiting: true,
            isByteTransfer: false,
            isTerminal: false,
            isRetryable: false,
        });
        const updated = {
            ...previous,
            ...fromJob(
                {
                    id: "j1",
                    status: "error",
                    phase: "failed",
                    current: 0,
                    total: 1000,
                },
                "remote",
            ),
        };
        expect(updated.isRetryable).toBeUndefined();
        expect(updated.waitReason).toBeUndefined();
        expect(updated.stageState).toBeUndefined();
        expect(updated.isWaiting).toBeUndefined();
        expect(
            projectTransferRow(updated, 10000, {
                deviceStage: false,
                hasOnLocate: false,
            }).canRetry,
        ).toBe(true);
    });

    it("normalizes legacy/local transfers strictly from machine enums", () => {
        const legacy = transfer({
            kind: "torrent",
            state: "uploading",
            stage: "waiting_for_staging",
            phase: "Active uploading text",
        });
        expect(normalizeStage(legacy)).toEqual({
            kind: "workspace",
            state: "waiting",
            phase: "waiting_for_staging",
            waitReason: "staging_space",
            workspaceKind: "torrent",
            waiting: true,
        });
    });

    it("groups multi-item stages structurally instead of splitting English phase prose", () => {
        const first = transfer({
            key: "a",
            name: "a.bin",
            stageKind: "upload",
            stageState: "active",
            stagePhase: "uploading",
            isWaiting: false,
            phase: "Uploading to Telegram · 1/3 Parts in Channel",
        });
        const second = transfer({
            key: "b",
            name: "b.bin",
            stageKind: "upload",
            stageState: "active",
            stagePhase: "uploading",
            isWaiting: false,
            phase: "Uploading to Telegram · 2/4 Parts in Channel",
        });
        const descA = stageGroupDescriptor(first);
        const descB = stageGroupDescriptor(second);
        expect(descA.key).toBe(descB.key);
        expect(descA.label).toBe("Uploading to Telegram");

        const batches = summarizeBatches([first, second], 10000);
        const progress = projectProgressStages(batches, 10000);
        expect(progress.rows).toHaveLength(1);
        expect(progress.rows[0]?.phase).toBe("Uploading to Telegram");
        expect(progress.rows[0]?.fileCount).toBe("2 files");
    });

    it("says that an interrupted upload was sent again, and does not ask for help", () => {
        const job = {
            id: "old",
            name: "movie.mkv",
            kind: "upload",
            status: "cancelled",
            phase: "replaced",
            stage_phase: "replaced",
            current: 500,
            total: 1000,
        };
        const item = transfer({
            ...fromJob({ ...job, replaced_by: "new" }),
            key: "old",
            jobId: "old",
        });
        expect(item).toMatchObject({
            state: "cancelled",
            stagePhase: "replaced",
            phase: "Interrupted by a restart. Sent again as a new upload.",
        });
        const row = projectTransferRow(item, 10000, {
            deviceStage: false,
            hasOnLocate: false,
        });
        expect(row).toMatchObject({ canRetry: false, needsOriginal: false });
        expect(fromJob({ ...job, phase: "cancelled" }).phase).toBe("Cancelled");
    });

    it("projects retry countdown, row flags, and collapsed summary from structural state", () => {
        const retrying = transfer({
            ...fromJob({
                id: "j1",
                name: "movie.mkv",
                kind: "upload",
                status: "running",
                phase: "retry_wait",
                stage_kind: "upload",
                stage_state: "waiting",
                stage_phase: "retry_wait",
                wait_reason: "retry_backoff",
                is_waiting: true,
                is_byte_transfer: false,
                is_terminal: false,
                is_retryable: false,
                current: 500,
                total: 1000,
                retry_at: 25,
            }),
            key: "j1",
            jobId: "j1",
            name: "movie.mkv",
            size: 1000,
            initiatedHere: true,
        });

        const metrics = projectTransferMetrics(retrying, 10000);
        expect(metrics.waiting).toBe(true);
        expect(metrics.retryIn).toBe(15);

        const row = projectTransferRow(retrying, 10000, {
            deviceStage: false,
            hasOnLocate: true,
        });
        expect(row.waiting).toBe(true);
        expect(row.showPercent).toBe(false);
        expect(row.canRetry).toBe(false);

        const summary = projectCollapsedSummary(
            summarizeBatches([retrying], 10000),
            null,
        );
        expect(summary.waiting).toBe(1);
        expect(summary.uploading).toBe(0);
        expect(summary.summary).toBe("1 waiting");
    });

    it("keeps device-stage folder filters mutually exclusive for failed Durable Jobs", () => {
        const items = [
            transfer({
                key: "received-done",
                state: "completed",
                jobId: "job-done",
                batchId: "folder",
                folderUpload,
                relativePath: "Pictures/done.jpg",
            }),
            transfer({
                key: "received-telegram",
                state: "uploading",
                jobId: "job-telegram",
                stage: "uploading",
                batchId: "folder",
                folderUpload,
                relativePath: "Pictures/telegram.jpg",
            }),
            transfer({
                key: "sending",
                state: "receiving",
                current: 20,
                batchId: "folder",
                folderUpload,
                relativePath: "Pictures/sending.jpg",
            }),
            transfer({
                key: "failed",
                state: "error",
                jobId: "job-failed",
                error: "Telegram failed",
                batchId: "folder",
                folderUpload,
                relativePath: "Pictures/failed.jpg",
            }),
            transfer({
                key: "cancelled",
                state: "cancelled",
                batchId: "folder",
                folderUpload,
                relativePath: "Pictures/cancelled.jpg",
            }),
        ].map((item) => ({ ...item, initiatedHere: true }));
        const batch = summarizeBatches(items, 10000)[0];
        if (!batch) throw new Error("Expected batch");
        const view = projectBatch(batch, true, "all", false);
        const counts = Object.fromEntries(
            view.filters.map((entry) => [entry.key, entry.count]),
        );
        expect(counts).toEqual({
            all: 5,
            active: 1,
            attention: 1,
            completed: 2,
            cancelled: 1,
        });
        expect(
            projectBatch(batch, true, "attention", false).filtered.map(
                (item) => item.key,
            ),
        ).toEqual(["failed"]);
        const failed = batch.items.find((item) => item.key === "failed");
        if (!failed) throw new Error("Expected failed file");
        expect(
            projectTransferRow(failed, 10000, {
                deviceStage: true,
                hasOnLocate: false,
            }).received,
        ).toBe(false);
    });

    it("names no running stage when only failures are left", () => {
        const items = ["error", "completed"].map((state) =>
            transfer({
                key: state,
                state: state as Transfer["state"],
                jobId: "job-" + state,
                batchId: "folder",
                folderUpload,
                relativePath: "Pictures/" + state,
            }),
        );
        const [batch] = summarizeBatches(items, 10000);
        if (!batch) throw new Error("Expected batch");
        expect(projectBatchStatus(batch, false)).toBe(
            "1 of 2 uploaded · 1 failed",
        );
    });

    it("keeps cleanup-pending rows out of Received so folder filter counts sum to total", () => {
        const items = [
            transfer({
                key: "cleanup",
                state: "completed",
                jobId: "job-cleanup",
                botIntakeCleanupPending: true,
                batchId: "folder",
                folderUpload,
                relativePath: "Pictures/cleanup.jpg",
            }),
            transfer({
                key: "done",
                state: "completed",
                jobId: "job-done",
                batchId: "folder",
                folderUpload,
                relativePath: "Pictures/done.jpg",
            }),
        ].map((item) => ({ ...item, initiatedHere: true }));
        const batch = summarizeBatches(items, 10000)[0];
        if (!batch) throw new Error("Expected batch");
        const view = projectBatch(batch, true, "all", false);
        expect(
            Object.fromEntries(
                view.filters.map((entry) => [entry.key, entry.count]),
            ),
        ).toEqual({ all: 2, attention: 1, completed: 1 });
        expect(
            projectBatch(batch, true, "attention", false).filtered.map(
                (item) => item.key,
            ),
        ).toEqual(["cleanup"]);
        expect(
            projectBatch(batch, true, "completed", false).filtered.map(
                (item) => item.key,
            ),
        ).toEqual(["done"]);
    });

    it("shows failed Durable Jobs in collapsed folder summaries while device uploads run", () => {
        const items = [
            transfer({
                key: "failed",
                state: "error",
                jobId: "job-failed",
                error: "Telegram failed",
                batchId: "folder",
                folderUpload,
                relativePath: "Pictures/failed.jpg",
            }),
            transfer({
                key: "sending",
                state: "receiving",
                current: 20,
                batchId: "folder",
                folderUpload,
                relativePath: "Pictures/sending.jpg",
            }),
        ].map((item) => ({ ...item, initiatedHere: true }));
        const batch = summarizeBatches(items, 10000)[0];
        if (!batch) throw new Error("Expected batch");
        // The failed file was sent, but it counts once, as failed.
        expect(projectBatchStatus(batch, true)).toBe(
            "Uploading from device · 0 of 2 received · 1 failed",
        );
    });

    it("orders running and queued panel groups oldest-first and finished newest-first", () => {
        const batches = summarizeBatches(
            [
                transfer({
                    key: "running-old",
                    state: "receiving",
                    current: 20,
                    batchCreatedAt: 1000,
                }),
                transfer({
                    key: "running-new",
                    state: "receiving",
                    current: 20,
                    batchCreatedAt: 4000,
                }),
                transfer({
                    key: "queued-tie-b",
                    state: "queued",
                    batchCreatedAt: 2000,
                }),
                transfer({
                    key: "queued-tie-a",
                    state: "queued",
                    batchCreatedAt: 2000,
                }),
                transfer({
                    key: "done-old",
                    state: "completed",
                    jobId: "old",
                    batchCreatedAt: 3000,
                }),
                transfer({
                    key: "done-new",
                    state: "completed",
                    jobId: "new",
                    batchCreatedAt: 9000,
                }),
            ],
            10000,
        );
        const groups = projectPanelGroups(batches, true, false);
        expect(
            groups.map((group) => [
                group.key,
                group.batches.map((batch) => batch.id),
            ]),
        ).toEqual([
            ["running", ["running-old", "running-new"]],
            ["queued", ["queued-tie-a", "queued-tie-b"]],
            ["finished", ["done-new", "done-old"]],
        ]);
    });

    it("projects WebDAV attribution on active and completed rows", () => {
        const named = transfer({
            key: "dav-done",
            state: "completed",
            webdav: { passwordName: "Rclone" },
            location: {
                available: true,
                folder_label: "Photos",
                folder_path: "/photos",
                display_path: "/Photos",
            },
        });
        expect(
            projectTransferRow(named, 10000, {
                deviceStage: false,
                hasOnLocate: true,
            }).webdavLabel,
        ).toBe("WebDAV · Rclone");
        const legacy = transfer({
            key: "dav-legacy",
            state: "uploading",
            webdav: { passwordName: null },
        });
        expect(
            projectTransferRow(legacy, 10000, {
                deviceStage: false,
                hasOnLocate: false,
            }).webdavLabel,
        ).toBe("WebDAV");
        expect(
            projectTransferRow(transfer({ key: "plain" }), 10000, {
                deviceStage: false,
                hasOnLocate: false,
            }).webdavLabel,
        ).toBeNull();
    });
});

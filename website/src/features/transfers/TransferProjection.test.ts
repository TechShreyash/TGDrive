import { describe, expect, it } from "vitest";
import { fromJob, type Transfer } from "./transfers";
import { summarizeBatches } from "./transferBatches";
import {
    isPrecheckingSource,
    isSourceWaiting,
    isWaitingStage,
    normalizeStage,
    projectCollapsedSummary,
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

describe("TransferProjection", () => {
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
});

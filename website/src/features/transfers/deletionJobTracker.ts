import type { Job } from "../../shared/types";
import type { TransferApiPort } from "./transferPorts";

export interface DeletionProgress {
    jobs: Job[];
    completed: number;
    error: string;
}

const deletionTerminal = new Set([
    "completed",
    "cancelled",
    "error",
    "failed",
    "interrupted",
]);

function deletionReturnedToTrash({ status, phase }: Job) {
    return (
        status !== "completed" &&
        phase !== "deletion_retry_pending" &&
        deletionTerminal.has(status)
    );
}

function deletionChangedTrashVisibility(before: Job | undefined, after: Job) {
    return (
        before !== undefined &&
        deletionReturnedToTrash(before) !== deletionReturnedToTrash(after)
    );
}

export interface DeletionJobTrackerDeps {
    api: Pick<TransferApiPort, "retryJob">;
    onChange: () => void;
    onRefresh: () => void;
}

export class DeletionJobTracker {
    private readonly api: Pick<TransferApiPort, "retryJob">;
    private readonly onChange: () => void;
    private readonly onRefresh: () => void;
    private deletionJobs: Job[] = [];
    private noticedDeletions = new Set<string>();
    private deletionVersion = 0;
    private deletionUpdates = new Map<string, number>();
    private deletionProgress: DeletionProgress = {
        jobs: [],
        completed: 0,
        error: "",
    };

    constructor(deps: DeletionJobTrackerDeps) {
        this.api = deps.api;
        this.onChange = deps.onChange;
        this.onRefresh = deps.onRefresh;
    }

    snapshot = (): DeletionProgress => this.deletionProgress;

    hasActive(): boolean {
        return this.deletionJobs.some(
            (job) => !deletionTerminal.has(job.status),
        );
    }

    captureVersion(): number {
        return this.deletionVersion;
    }

    track(jobs: Pick<Job, "id" | "name">[]) {
        if (!jobs.length) return;
        if (!this.hasActive()) this.noticedDeletions.clear();
        for (const job of jobs) {
            const queued: Job = {
                ...job,
                kind: "delete",
                status: "queued",
                phase: "queued",
                current: 0,
                total: 0,
            };
            this.deletionJobs = [
                ...this.deletionJobs.filter((old) => old.id !== job.id),
                queued,
            ];
            this.noticedDeletions.add(job.id);
            this.deletionUpdates.set(job.id, ++this.deletionVersion);
        }
        this.updateProgress();
        this.onChange();
        this.onRefresh();
    }

    dismiss = () => {
        for (const job of this.deletionJobs)
            if (job.status === "completed")
                this.noticedDeletions.delete(job.id);
        this.updateProgress(this.deletionProgress.error);
        this.onChange();
    };

    async retry(id: string) {
        if (
            !this.deletionJobs.some(
                (job) => job.id === id && job.kind === "delete",
            )
        )
            return;
        const job = await this.api.retryJob(id);
        const previous = this.deletionJobs.find((old) => old.id === id);
        this.deletionJobs = [
            ...this.deletionJobs.filter((old) => old.id !== id),
            job,
        ];
        this.noticedDeletions.add(id);
        this.deletionUpdates.set(id, ++this.deletionVersion);
        this.updateProgress();
        this.onChange();
        if (deletionChangedTrashVisibility(previous, job))
            window.dispatchEvent(
                new CustomEvent("tgdrive:files-changed", {
                    detail: { deletion: true },
                }),
            );
        // A poll started before this retry must be followed by a fresh request.
        this.onRefresh();
    }

    reconcilePolledJobs(polledJobs: Job[], capturedVersion: number): boolean {
        const latestDeletions = new Map(
            this.deletionJobs.map((job) => [job.id, job]),
        );
        this.deletionJobs = polledJobs
            .filter((job) => job.kind === "delete")
            .map((job) => {
                // Do not replace accepted work with a response captured before it started.
                if ((this.deletionUpdates.get(job.id) || 0) > capturedVersion)
                    return latestDeletions.get(job.id) || job;
                this.deletionUpdates.delete(job.id);
                return job;
            });
        for (const [id, version] of this.deletionUpdates)
            if (
                version > capturedVersion &&
                !this.deletionJobs.some((job) => job.id === id)
            )
                this.deletionJobs.push(latestDeletions.get(id)!);
        for (const job of this.deletionJobs)
            if (!deletionTerminal.has(job.status))
                this.noticedDeletions.add(job.id);
        this.updateProgress();
        return this.deletionJobs.some((job) =>
            deletionChangedTrashVisibility(latestDeletions.get(job.id), job),
        );
    }

    recordPollError() {
        this.updateProgress(
            this.hasActive()
                ? "Could not check deletion progress. Retrying automatically…"
                : "",
        );
    }

    private updateProgress(error = "") {
        this.deletionProgress = {
            jobs: this.deletionJobs,
            completed: this.deletionJobs.filter(
                (job) =>
                    job.status === "completed" &&
                    this.noticedDeletions.has(job.id),
            ).length,
            error,
        };
    }
}

import type { Job, JobChanges } from "../../shared/types";

/**
 * The server's job list, kept current from its changes.
 *
 * The first request, and every answer with `complete`, replaces the whole list.
 * That also happens when another server process answers, because it cannot know
 * this cursor. Each tab keeps its own list and cursor in memory only.
 */
export class JobList {
    private jobs = new Map<string, Job>();
    private revision = "";

    /** Where the next request continues. Empty asks for the whole list. */
    get since(): string {
        return this.revision;
    }

    /** Signing out can change what this browser may see, so start again. */
    clear() {
        this.jobs.clear();
        this.revision = "";
    }

    /** Take in one answer. Returns every known job and which ones were sent. */
    merge(changes: JobChanges): { jobs: Job[]; sent: Set<string> } {
        if (changes.complete !== false) this.jobs.clear();
        for (const id of changes.removed ?? []) this.jobs.delete(id);
        for (const job of changes.jobs) this.jobs.set(job.id, job);
        this.revision = changes.revision ?? "";
        return {
            jobs: [...this.jobs.values()].sort(
                (a, b) => (b.created_at ?? 0) - (a.created_at ?? 0),
            ),
            sent: new Set(changes.jobs.map((job) => job.id)),
        };
    }
}

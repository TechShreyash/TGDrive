import { ApiError } from "../../shared/api";
import type { CancelledTransfer, Job } from "../../shared/types";
import type { TransferApiPort } from "./transferPorts";

/** Small enough to finish before a proxy ends the request. The server takes 1,000. */
export const CANCELLATION_GROUP_SIZE = 100;
const GATHER_MS = 50;

interface Waiting {
    id: string;
    resolve: (job: Job | undefined) => void;
    reject: (error: unknown) => void;
}

/** Sends cancellations asked for at about the same time in one request. */
export class CancellationGroup {
    private readonly api: Pick<TransferApiPort, "cancelTransfers">;
    private waiting: Waiting[] = [];
    private timer: ReturnType<typeof setTimeout> | undefined;

    constructor(api: Pick<TransferApiPort, "cancelTransfers">) {
        this.api = api;
    }

    /** The job as the server left it, or nothing when only a receipt existed. */
    cancel(id: string): Promise<Job | undefined> {
        return new Promise((resolve, reject) => {
            this.waiting.push({ id, resolve, reject });
            if (this.waiting.length >= CANCELLATION_GROUP_SIZE)
                void this.send();
            else this.timer ??= setTimeout(() => void this.send(), GATHER_MS);
        });
    }

    private async send() {
        clearTimeout(this.timer);
        this.timer = undefined;
        const group = this.waiting.splice(0);
        let results: Map<string, CancelledTransfer>;
        try {
            const reply = await this.api.cancelTransfers(
                group.map((entry) => entry.id),
            );
            results = new Map(
                reply.results.map((result) => [result.id, result]),
            );
        } catch (error) {
            for (const entry of group) entry.reject(error);
            return;
        }
        for (const entry of group) {
            const result = results.get(entry.id);
            if (result && result.error === undefined)
                entry.resolve(result.job ?? undefined);
            else
                entry.reject(
                    new ApiError(
                        result?.error ||
                            "The server did not confirm this cancellation.",
                        result?.status ?? 0,
                        result?.code ?? "",
                    ),
                );
        }
    }
}

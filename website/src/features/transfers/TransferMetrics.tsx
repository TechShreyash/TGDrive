import { formatBytes } from "../../shared/types";
import { formatDuration } from "./progress";
import { projectTransferMetrics } from "./TransferProjection";
import type { Transfer } from "./transfers";

export function TransferMetrics({
    item,
    now,
}: {
    item: Transfer;
    now: number;
}) {
    const { details, waiting, retryIn, remaining, isArchive } =
        projectTransferMetrics(item, now);
    return (
        <span className="transfer-metrics" data-timing={details.timing}>
            {remaining && <span>{remaining}</span>}
            {details.rate && !waiting ? (
                <span
                    className="transfer-speed"
                    title="Speed during this stage"
                >
                    {formatBytes(details.rate)}/s
                </span>
            ) : null}
            {details.eta !== undefined && !waiting && (
                <span
                    className="transfer-eta"
                    title={
                        isArchive
                            ? "Estimated time for this stage. Saving files may take longer."
                            : "Estimated upload time for this stage. Verification and publishing may take longer."
                    }
                >
                    About {formatDuration(Math.max(1, Math.ceil(details.eta)))}{" "}
                    remaining
                </span>
            )}
            {details.timing === "stalled" && (
                <span className="transfer-timing-state">
                    No recent progress
                </span>
            )}
            {details.timing === "waiting" && retryIn > 0 && (
                <span className="transfer-timing-state">
                    Retry in {formatDuration(retryIn)}
                </span>
            )}
            {details.timing === "finishing" && (
                <span className="transfer-timing-state">
                    Finishing this stage…
                </span>
            )}
        </span>
    );
}

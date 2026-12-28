import { formatBytes } from "../../shared/types";
import { formatDuration } from "./progress";
import { projectTransferMetrics } from "./TransferProjection";
import type { Transfer } from "./transfers";

/** Rows with little room show the short words from TransferRow.css. */
export function TransferEta({
    seconds,
    title,
}: {
    seconds: number;
    title: string;
}) {
    const time = formatDuration(Math.max(1, Math.ceil(seconds)));
    return (
        <span
            className="transfer-eta"
            title={title}
            data-short={time + " left"}
        >
            <span>{`About ${time} remaining`}</span>
        </span>
    );
}

export function TransferMetrics({
    item,
    now,
}: {
    item: Transfer;
    now: number;
}) {
    const { details, waiting, retryIn, remaining, isArchive } =
        projectTransferMetrics(item, now);
    const hasEta = details.eta !== undefined && !waiting;
    return (
        <span className="transfer-metrics" data-timing={details.timing}>
            {details.rate && !waiting ? (
                <span
                    className="transfer-speed"
                    title="Speed during this stage"
                >
                    {formatBytes(details.rate)}/s
                </span>
            ) : null}
            {hasEta && (
                <TransferEta
                    seconds={details.eta ?? 0}
                    title={
                        isArchive
                            ? "Estimated time for this stage. Saving files may take longer."
                            : "Estimated upload time for this stage. Verification and publishing may take longer."
                    }
                />
            )}
            {/* Close to the end, the bytes left say more than the percentage. */}
            {remaining && details.timing === "calculating" && (
                <span className="transfer-eta">{remaining}</span>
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

import { resourceBytes as formatBytes } from "./performanceApi";

export function UsageMeter({
    label,
    used,
    total,
    detail,
    percent = false,
    unavailableLabel = "Unavailable",
}: {
    label: string;
    used: number;
    total: number;
    detail?: string;
    percent?: boolean;
    unavailableLabel?: string;
}) {
    const valid = Number.isFinite(used) && Number.isFinite(total) && total > 0;
    const bounded = valid ? Math.min(total, Math.max(0, used)) : 0;
    return (
        <div className="performance-usage">
            <div>
                <span>{label}</span>
                <strong>
                    {valid
                        ? percent
                            ? Math.max(0, used).toFixed(1) + "%"
                            : formatBytes(Math.max(0, used)) +
                              " / " +
                              formatBytes(total)
                        : total === 0 && used === 0
                          ? "Disabled"
                          : unavailableLabel}
                </strong>
            </div>
            {valid && (
                <progress aria-label={label} value={bounded} max={total} />
            )}
            {detail && <small>{detail}</small>}
        </div>
    );
}

import type { ReactNode } from "react";
import { Spinner } from "../../shared/components";
import { getTimezone } from "../../shared/types";

/**
 * The one layout of files and folders: name, numbers and actions first, then a
 * status line. The bar lies on the lower edge, so it never moves other rows.
 */
export function TransferRowFrame({
    icon,
    title,
    percent,
    status,
    statusWraps = false,
    numbers,
    actions,
    bar,
}: {
    icon: ReactNode;
    title: ReactNode;
    percent?: string;
    status: ReactNode;
    /** Errors are never cut off. */
    statusWraps?: boolean;
    numbers: ReactNode;
    actions: ReactNode;
    bar: ReactNode;
}) {
    return (
        <>
            <div className="transfer-state-icon" aria-hidden="true">
                {icon}
            </div>
            <div className="transfer-item-title">{title}</div>
            {percent && (
                <span className="transfer-batch-percent">{percent}</span>
            )}
            <div className="transfer-row-body">
                <div
                    className="transfer-row-status"
                    data-wraps={statusWraps || undefined}
                >
                    {status}
                </div>
                <div className="transfer-row-details">{numbers}</div>
            </div>
            <div className="transfer-item-actions">{actions}</div>
            {bar}
        </>
    );
}

/** A row button that cannot send its request twice. */
export function TransferAction({
    label,
    text,
    title,
    icon,
    pending = false,
    onClick,
}: {
    label: string;
    text?: string;
    title?: string;
    icon: ReactNode;
    pending?: boolean;
    onClick: () => void;
}) {
    return (
        <button
            type="button"
            className={text ? "text-button transfer-retry" : "icon-button"}
            aria-label={label}
            title={title}
            disabled={pending}
            aria-busy={pending || undefined}
            onClick={onClick}
        >
            {pending ? <Spinner /> : icon}
            {text && <span>{text}</span>}
        </button>
    );
}

export function TransferTime({
    at,
    className,
}: {
    at: number;
    className: string;
}) {
    const format = (dateStyle: "full" | "medium") =>
        new Intl.DateTimeFormat(undefined, {
            dateStyle,
            timeStyle: "short",
            timeZone: getTimezone(),
        }).format(at);
    return (
        <time
            className={className}
            dateTime={new Date(at).toISOString()}
            title={format("full")}
        >
            {format("medium")}
        </time>
    );
}

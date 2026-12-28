import { formatBytes, formatTimestamp } from "../../shared/types";
import { formatDuration } from "../transfers/progress";

export interface LogDetails {
    size?: number | null;
    seconds?: number | null;
    items?: number | null;
    destination?: string | null;
    count?: number | null;
    first_at?: number | null;
    examples?: string[] | null;
    version?: string | null;
    uploads?: number | null;
    downloads?: number | null;
    disk_cache?: number | null;
    memory_cache?: number | null;
    staging?: number | null;
    job?: string | null;
    account?: string | null;
    attempt?: number | null;
    error?: string | null;
}

export type LogOutcome = "Failed" | "Warning" | "Completed" | "Cancelled";

export interface LogEvent {
    event_id: string;
    at: number;
    area: string;
    outcome: LogOutcome;
    filename?: string | null;
    code?: string | null;
    next_step?: string | null;
    connection_position?: number | null;
    summary?: string | null;
    support_text?: string;
    details?: LogDetails | null;
}

const SERVICE_AREAS = new Set(["Connections", "Database"]);

export function isProblem(event: LogEvent): boolean {
    return event.outcome === "Failed" || event.outcome === "Warning";
}

/** What the event is about: a file, a folder, or the event itself. */
export function eventTitle(event: LogEvent): string {
    return (
        event.filename ||
        ((event.details?.count ?? 1) > 1 && event.details?.destination) ||
        event.summary ||
        event.area
    );
}

/** Short facts for the row, in the order in which people ask for them. */
export function eventFacts(event: LogEvent): string[] {
    const { size, items, destination, seconds, account } = event.details ?? {};
    const facts: string[] = [];
    if (event.connection_position != null)
        facts.push("Saved connection " + event.connection_position);
    if (account && event.area === "Connections") facts.push(account);
    if (items) facts.push(items + (items === 1 ? " file" : " files"));
    if (size) facts.push(formatBytes(size));
    if (destination && destination !== eventTitle(event))
        facts.push("To " + destination);
    if (seconds != null) {
        const duration = formatDuration(Math.max(1, Math.round(seconds)));
        facts.push(
            (SERVICE_AREAS.has(event.area) ? "Lasted " : "Took ") + duration,
        );
        if (size && seconds >= 1 && event.outcome === "Completed")
            facts.push(formatBytes(size / seconds) + "/s");
    }
    return facts;
}

/** Everything that helps to find the same work in the container log. */
export function technicalDetails(event: LogEvent): [string, string][] {
    const details = event.details ?? {};
    const rows: [string, string | number | null | undefined][] = [
        ["Time", formatTimestamp(event.at)],
        ["First event", details.first_at && formatTimestamp(details.first_at)],
        ["Events", (details.count ?? 1) > 1 ? details.count : null],
        ["Files", details.examples?.join(", ")],
        ["Code", event.code],
        ["Error type", details.error],
        ["Attempt", details.attempt],
        ["Account", details.account],
        ["Job ID", details.job],
        ["Version", details.version],
        ["Uploads per account", details.uploads],
        ["Downloads at once", details.downloads],
        ["Media cache on disk", bytes(details.disk_cache)],
        ["Media cache in memory", bytes(details.memory_cache)],
        ["Temporary storage", bytes(details.staging)],
    ];
    return rows.flatMap(([label, value]) =>
        value == null || value === "" || value === 0
            ? []
            : [[label, String(value)] as [string, string]],
    );
}

function bytes(value: number | null | undefined): string | null {
    return value == null ? null : formatBytes(value);
}

export function searchText(event: LogEvent): string {
    return [
        event.area,
        event.filename,
        event.outcome,
        event.summary,
        event.next_step,
        ...eventFacts(event),
        ...technicalDetails(event).map(([, value]) => value),
    ]
        .join(" ")
        .toLowerCase();
}

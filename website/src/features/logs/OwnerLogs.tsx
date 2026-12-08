import { Button, NativeSelect, TextInput } from "@mantine/core";
import { RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";
import { errorMessage, request } from "../../shared/api";
import { ErrorNotice, Spinner } from "../../shared/components";
import { formatTimestamp } from "../../shared/types";
import "./OwnerLogs.css";

interface LogEvent {
    at: number;
    area: string;
    outcome: "Failed" | "Completed" | "Cancelled";
    filename?: string | null;
    code?: string | null;
    next_step?: string | null;
}

interface LogSnapshot {
    events: LogEvent[];
    oldest_at: number | null;
}

const PAGE_SIZE = 30;
const DAY_MS = 86400000;
const RETENTION_MS = 30 * DAY_MS;
const REFRESH_MS = 60000;

const explanations: Record<string, string> = {
    UPLOAD_INTERRUPTED: "TGDrive stopped before the upload finished.",
    RECOVERY_REQUIRED: "Storage recovery is required.",
    DATABASE_UNAVAILABLE: "The database was unavailable.",
    STAGING_FULL: "There was not enough temporary storage.",
    TELEGRAM_CREDENTIALS_REVOKED: "Telegram rejected the account credentials.",
    TELEGRAM_CHANNEL_ACCESS:
        "The account could not access the storage channel.",
    TELEGRAM_ACCOUNT_REMOVED: "The Telegram account was removed.",
    REMOTE_RETRIES_EXHAUSTED:
        "The source could not be downloaded after retrying.",
    REMOTE_URL_BLOCKED: "TGDrive blocked access to the source.",
    REMOTE_FILE_TOO_LARGE: "The source exceeded the upload limit.",
    CHECKPOINT_FAILED: "The backup checkpoint could not be confirmed.",
    TRANSPORT_INTERRUPTED: "The connection was interrupted.",
    REMOTE_HTTP_ERROR: "The source returned an error.",
};

function logExplanation(code: LogEvent["code"]): string {
    if (!code) return "";
    const response = /^REMOTE_HTTP_(\d{3})$/.exec(code);
    return response
        ? "The source returned HTTP " + response[1] + "."
        : (explanations[code] ?? "");
}

export default function OwnerLogs() {
    const [snapshot, setSnapshot] = useState<LogSnapshot | null>(null);
    const [loading, setLoading] = useState(true);
    const [reload, setReload] = useState(0);
    const [error, setError] = useState("");
    const [query, setQuery] = useState("");
    const [area, setArea] = useState("");
    const [days, setDays] = useState("");
    const [limit, setLimit] = useState(PAGE_SIZE);

    useEffect(() => {
        const controller = new AbortController();
        let timer: number;
        const load = async () => {
            let nextRefresh = REFRESH_MS;
            try {
                const result = await request<LogSnapshot>(
                    "/api/v1/logs",
                    undefined,
                    {
                        signal: controller.signal,
                    },
                );
                if (controller.signal.aborted) return;
                setSnapshot(result);
                setError("");
                if (result.oldest_at != null) {
                    const untilExpiry =
                        result.oldest_at * 1000 + RETENTION_MS - Date.now();
                    nextRefresh = Math.min(
                        REFRESH_MS,
                        Math.max(1000, untilExpiry),
                    );
                }
            } catch (cause) {
                if (!controller.signal.aborted) setError(errorMessage(cause));
            } finally {
                if (!controller.signal.aborted) {
                    setLoading(false);
                    timer = window.setTimeout(load, nextRefresh);
                }
            }
        };
        void load();
        return () => {
            controller.abort();
            window.clearTimeout(timer);
        };
    }, [reload]);

    const now = Date.now();
    const events = (snapshot?.events ?? []).filter(
        (event) => event.at * 1000 > now - RETENTION_MS,
    );
    const oldestEvent = events.at(-1)?.at;
    const areas = [...new Set(events.map((event) => event.area))].sort();
    const cutoff = days ? now - Number(days) * DAY_MS : 0;
    const term = query.trim().toLowerCase();
    const filtered = events.filter(
        (event) =>
            (!area || event.area === area) &&
            event.at * 1000 >= cutoff &&
            (!term ||
                [
                    event.area,
                    event.filename,
                    event.outcome,
                    event.code,
                    logExplanation(event.code),
                    event.next_step,
                ]
                    .join(" ")
                    .toLowerCase()
                    .includes(term)),
    );

    return (
        <div className="owner-logs" aria-busy={loading}>
            <div className="owner-logs-toolbar">
                <TextInput
                    label="Search logs"
                    type="search"
                    placeholder="Filename or message"
                    value={query}
                    onChange={(event) => {
                        setQuery(event.currentTarget.value);
                        setLimit(PAGE_SIZE);
                    }}
                />
                <NativeSelect
                    label="Area"
                    data={[
                        { label: "All areas", value: "" },
                        ...areas.map((value) => ({ label: value, value })),
                    ]}
                    value={area}
                    onChange={(event) => {
                        setArea(event.currentTarget.value);
                        setLimit(PAGE_SIZE);
                    }}
                />
                <NativeSelect
                    label="Date range"
                    data={[
                        { label: "All retained dates", value: "" },
                        { label: "Last 24 hours", value: "1" },
                        { label: "Last 7 days", value: "7" },
                        { label: "Last 30 days", value: "30" },
                    ]}
                    value={days}
                    onChange={(event) => {
                        setDays(event.currentTarget.value);
                        setLimit(PAGE_SIZE);
                    }}
                />
                <Button
                    variant="default"
                    leftSection={<RefreshCw size={16} aria-hidden="true" />}
                    disabled={loading}
                    onClick={() => {
                        setLoading(true);
                        setError("");
                        setReload((current) => current + 1);
                    }}
                >
                    Refresh
                </Button>
            </div>
            <ErrorNotice message={error} />
            <p className="owner-logs-range">
                Oldest available event{" "}
                {oldestEvent == null ? "—" : formatTimestamp(oldestEvent)}
            </p>
            {loading && !snapshot && (
                <p role="status">
                    <Spinner /> Loading logs…
                </p>
            )}
            {snapshot && !filtered.length && (
                <p role="status">
                    {events.length
                        ? "No events match these filters."
                        : "No transfer events have been recorded yet."}
                </p>
            )}
            {filtered.length > 0 && (
                <ol
                    className="owner-logs-timeline"
                    aria-label="Transfer events"
                >
                    {filtered.slice(0, limit).map((event, index) => (
                        <li key={event.at + ":" + index}>
                            <time
                                dateTime={new Date(
                                    event.at * 1000,
                                ).toISOString()}
                            >
                                {formatTimestamp(event.at)}
                            </time>
                            <div className="owner-logs-event">
                                <div className="owner-logs-event-title">
                                    <strong>
                                        {event.filename || event.area}
                                    </strong>
                                    <span
                                        data-failed={
                                            event.outcome === "Failed" ||
                                            undefined
                                        }
                                    >
                                        {event.outcome}
                                    </span>
                                </div>
                                {event.filename && <span>{event.area}</span>}
                                {logExplanation(event.code) && (
                                    <p>{logExplanation(event.code)}</p>
                                )}
                                {event.next_step && <p>{event.next_step}</p>}
                            </div>
                        </li>
                    ))}
                </ol>
            )}
            {filtered.length > limit && (
                <Button
                    variant="default"
                    onClick={() => setLimit((current) => current + PAGE_SIZE)}
                >
                    Show older events
                </Button>
            )}
        </div>
    );
}

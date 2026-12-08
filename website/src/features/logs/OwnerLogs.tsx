import { Button, Checkbox, NativeSelect, TextInput } from "@mantine/core";
import {
    CircleCheck,
    CircleMinus,
    CircleX,
    RefreshCw,
    Search,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { errorMessage, request } from "../../shared/api";
import { ErrorNotice, Spinner } from "../../shared/components";
import { formatTimestamp, getTimezone } from "../../shared/types";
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
const outcomeIcons = {
    Failed: CircleX,
    Completed: CircleCheck,
    Cancelled: CircleMinus,
};

const explanations: Record<string, string> = {
    UPLOAD_INTERRUPTED: "TGDrive stopped before the upload finished.",
    IMPORT_INTERRUPTED: "TGDrive stopped before this import finished.",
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
    const [failedOnly, setFailedOnly] = useState(false);
    const [limit, setLimit] = useState(PAGE_SIZE);
    const searchInput = useRef<HTMLInputElement>(null);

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
    const areas = [...new Set([area, ...events.map((event) => event.area)])]
        .filter(Boolean)
        .sort();
    const cutoff = days ? now - Number(days) * DAY_MS : 0;
    const term = query.trim().toLowerCase();
    const filtering = Boolean(term || area || days || failedOnly);
    const timeZone = getTimezone();
    const dayFormat = new Intl.DateTimeFormat(undefined, {
        timeZone,
        dateStyle: "long",
    });
    const timeFormat = new Intl.DateTimeFormat(undefined, {
        timeZone,
        hour: "numeric",
        minute: "2-digit",
        second: "2-digit",
    });
    const filtered = events.filter(
        (event) =>
            (!area || event.area === area) &&
            (!failedOnly || event.outcome === "Failed") &&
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
                <div className="owner-logs-search">
                    <TextInput
                        ref={searchInput}
                        classNames={{ input: "owner-logs-search-input" }}
                        label="Search logs"
                        type="search"
                        placeholder="Filename or message"
                        leftSection={<Search size={16} aria-hidden="true" />}
                        value={query}
                        onChange={(event) => {
                            setQuery(event.currentTarget.value);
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
                        { label: "All dates", value: "" },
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
            </div>
            <div className="owner-logs-summary">
                <div className="owner-logs-options">
                    <Checkbox
                        label="Failures only"
                        classNames={{ label: "owner-logs-failures-label" }}
                        checked={failedOnly}
                        onChange={(event) => {
                            setFailedOnly(event.currentTarget.checked);
                            setLimit(PAGE_SIZE);
                        }}
                    />
                    {filtering && (
                        <Button
                            variant="subtle"
                            onClick={() => {
                                setQuery("");
                                setArea("");
                                setDays("");
                                setFailedOnly(false);
                                setLimit(PAGE_SIZE);
                                searchInput.current?.focus();
                            }}
                        >
                            Clear filters
                        </Button>
                    )}
                </div>
                {snapshot && (
                    <div className="owner-logs-range">
                        <span role="status">
                            {filtering
                                ? filtered.length +
                                  " of " +
                                  events.length +
                                  " events"
                                : events.length +
                                  (events.length === 1 ? " event" : " events")}
                        </span>
                        {oldestEvent != null && (
                            <span>
                                Oldest available event{" "}
                                {dayFormat.format(oldestEvent * 1000)}
                            </span>
                        )}
                    </div>
                )}
            </div>
            <ErrorNotice message={error} />
            {loading && !snapshot && (
                <p role="status" className="owner-logs-empty">
                    <Spinner /> Loading logs…
                </p>
            )}
            {snapshot && !filtered.length && (
                <p role="status" className="owner-logs-empty">
                    {events.length
                        ? "No events match these filters."
                        : "No transfer events have been recorded yet."}
                </p>
            )}
            {filtered.length > 0 && (
                <ol
                    className="owner-logs-timeline"
                    role="list"
                    aria-label="Transfer events"
                >
                    {filtered.slice(0, limit).map((event, index) => {
                        const timestamp = event.at * 1000;
                        const day = dayFormat.format(timestamp);
                        const previousDay = index
                            ? dayFormat.format(filtered[index - 1].at * 1000)
                            : "";
                        const Icon = outcomeIcons[event.outcome];
                        const explanation = logExplanation(event.code);
                        const nextStep =
                            event.next_step &&
                            event.next_step.charAt(0).toUpperCase() +
                                event.next_step.slice(1);
                        return (
                            <li key={event.at + ":" + index}>
                                {day !== previousDay && (
                                    <h2 className="owner-logs-day">{day}</h2>
                                )}
                                <div
                                    className="owner-logs-row"
                                    data-outcome={event.outcome}
                                >
                                    <span className="owner-logs-marker">
                                        <Icon size={18} aria-hidden="true" />
                                    </span>
                                    <div className="owner-logs-event">
                                        <strong className="owner-logs-filename">
                                            {event.filename || event.area}
                                        </strong>
                                        <div className="owner-logs-event-meta">
                                            <span className="owner-logs-outcome">
                                                {event.outcome}
                                            </span>
                                            {event.filename && (
                                                <span>{event.area}</span>
                                            )}
                                        </div>
                                        {explanation && <p>{explanation}</p>}
                                        {nextStep && (
                                            <p className="owner-logs-next-step">
                                                {nextStep}
                                            </p>
                                        )}
                                    </div>
                                    <time
                                        dateTime={new Date(
                                            timestamp,
                                        ).toISOString()}
                                        title={formatTimestamp(event.at)}
                                    >
                                        {timeFormat.format(timestamp)}
                                    </time>
                                </div>
                            </li>
                        );
                    })}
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

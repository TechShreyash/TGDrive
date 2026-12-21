import {
    Button,
    Checkbox,
    NativeSelect,
    Textarea,
    TextInput,
} from "@mantine/core";
import {
    CircleCheck,
    CircleMinus,
    CircleX,
    Copy,
    RefreshCw,
    Search,
} from "lucide-react";
import { useCallback, useId, useMemo, useRef, useState } from "react";
import { errorMessage, request } from "../../shared/api";
import { usePolledResource } from "../../shared/usePolledResource";
import {
    ErrorNotice,
    Modal,
    Spinner,
    ToastNotice,
} from "../../shared/components";
import { formatTimestamp, getTimezone } from "../../shared/types";
import "./OwnerLogs.css";

interface LogEvent {
    event_id: string;
    at: number;
    area: string;
    outcome: "Failed" | "Completed" | "Cancelled";
    filename?: string | null;
    code?: string | null;
    next_step?: string | null;
    connection_position?: number | null;
    summary: string | null;
    support_text: string;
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

function connectionLabel(event: LogEvent): string | null {
    return event.connection_position == null
        ? null
        : "Saved connection " + event.connection_position;
}

export default function OwnerLogs({
    onNotice,
}: {
    onNotice?: (message: string, error?: boolean) => void;
} = {}) {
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
    const eventIdPrefix = useId();
    const [manualCopy, setManualCopy] = useState("");
    const [copied, setCopied] = useState<{
        message: string;
        error: boolean;
    } | null>(null);

    const copySupportDetails = async (details: string) => {
        try {
            await navigator.clipboard.writeText(details);
            if (onNotice) onNotice("Support details copied.");
            else
                setCopied({ message: "Support details copied.", error: false });
        } catch {
            setCopied(null);
            setManualCopy(details);
        }
    };

    const load = useCallback(async (signal: AbortSignal) => {
        let nextRefresh = REFRESH_MS;
        try {
            const result = await request<LogSnapshot>(
                "/api/v1/logs",
                undefined,
                {
                    signal,
                },
            );
            if (signal.aborted) return false;
            setSnapshot(result);
            setError("");
            if (result.oldest_at != null) {
                const untilExpiry =
                    result.oldest_at * 1000 + RETENTION_MS - Date.now();
                nextRefresh = Math.min(REFRESH_MS, Math.max(1000, untilExpiry));
            }
            return nextRefresh;
        } catch (cause) {
            if (!signal.aborted) setError(errorMessage(cause));
            return false;
        } finally {
            if (!signal.aborted) setLoading(false);
        }
    }, []);
    usePolledResource(load, REFRESH_MS, true, reload);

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
    const dayFormat = useMemo(
        () =>
            new Intl.DateTimeFormat(undefined, { timeZone, dateStyle: "long" }),
        [timeZone],
    );
    const timeFormat = useMemo(
        () =>
            new Intl.DateTimeFormat(undefined, {
                timeZone,
                hour: "numeric",
                minute: "2-digit",
                second: "2-digit",
            }),
        [timeZone],
    );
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
                    event.summary,
                    connectionLabel(event),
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
                        : "No events have been recorded yet."}
                </p>
            )}
            {filtered.length > 0 && (
                <ol
                    className="owner-logs-timeline"
                    role="list"
                    aria-label="Recent events"
                >
                    {filtered.slice(0, limit).map((event, index) => {
                        const timestamp = event.at * 1000;
                        const day = dayFormat.format(timestamp);
                        const previous = index
                            ? filtered[index - 1]
                            : undefined;
                        const previousDay = previous
                            ? dayFormat.format(previous.at * 1000)
                            : "";
                        const Icon = outcomeIcons[event.outcome];
                        const title =
                            event.filename || event.summary || event.area;
                        const id = eventIdPrefix + event.event_id;
                        const titleId = id + "-title";
                        const timeId = id + "-time";
                        const connectionId = id + "-connection";
                        const connection = connectionLabel(event);
                        const nextStep =
                            event.next_step &&
                            event.next_step.charAt(0).toUpperCase() +
                                event.next_step.slice(1);
                        return (
                            <li key={event.event_id}>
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
                                        <strong
                                            className="owner-logs-filename"
                                            id={titleId}
                                        >
                                            {title}
                                        </strong>
                                        <div className="owner-logs-event-meta">
                                            <span className="owner-logs-outcome">
                                                {event.outcome}
                                            </span>
                                            {title !== event.area && (
                                                <span>{event.area}</span>
                                            )}
                                            {connection && (
                                                <span id={connectionId}>
                                                    {connection}
                                                </span>
                                            )}
                                        </div>
                                        {event.summary &&
                                            event.summary !== title && (
                                                <p>{event.summary}</p>
                                            )}
                                        {nextStep && (
                                            <p className="owner-logs-next-step">
                                                {nextStep}
                                            </p>
                                        )}
                                    </div>
                                    <div className="owner-logs-row-details">
                                        <time
                                            id={timeId}
                                            dateTime={new Date(
                                                timestamp,
                                            ).toISOString()}
                                            title={formatTimestamp(event.at)}
                                        >
                                            {timeFormat.format(timestamp)}
                                        </time>
                                        {event.support_text && (
                                            <Button
                                                variant="subtle"
                                                size="compact-sm"
                                                leftSection={
                                                    <Copy
                                                        size={16}
                                                        aria-hidden="true"
                                                    />
                                                }
                                                aria-describedby={[
                                                    titleId,
                                                    connection && connectionId,
                                                    timeId,
                                                ]
                                                    .filter(Boolean)
                                                    .join(" ")}
                                                onClick={() =>
                                                    void copySupportDetails(
                                                        event.support_text,
                                                    )
                                                }
                                            >
                                                Copy Support Details
                                            </Button>
                                        )}
                                    </div>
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
            {copied && (
                <ToastNotice toast={copied} close={() => setCopied(null)} />
            )}
            {manualCopy && (
                <Modal
                    title="Copy Support Details"
                    description="Select and copy the details below."
                    onClose={() => setManualCopy("")}
                >
                    <Textarea
                        aria-label="Support details"
                        readOnly
                        autosize
                        minRows={5}
                        value={manualCopy}
                        onFocus={(event) => event.currentTarget.select()}
                    />
                </Modal>
            )}
        </div>
    );
}

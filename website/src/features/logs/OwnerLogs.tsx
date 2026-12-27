import {
    Button,
    Checkbox,
    NativeSelect,
    Textarea,
    TextInput,
} from "@mantine/core";
import {
    ChevronDown,
    CircleCheck,
    CircleMinus,
    CircleX,
    Copy,
    RefreshCw,
    ScrollText,
    Search,
    TriangleAlert,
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
import { getTimezone } from "../../shared/types";
import {
    eventFacts,
    eventTitle,
    isProblem,
    searchText,
    technicalDetails,
    type LogEvent,
} from "./logEvent";
import "./OwnerLogs.css";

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
    Warning: TriangleAlert,
    Completed: CircleCheck,
    Cancelled: CircleMinus,
};

function LogRow({
    event,
    time,
    onCopy,
}: {
    event: LogEvent;
    time: string;
    onCopy: (details: string) => void;
}) {
    const [open, setOpen] = useState(false);
    const id = useId();
    const Icon = outcomeIcons[event.outcome];
    const title = eventTitle(event);
    const summary = event.summary === title ? null : event.summary;
    const facts = eventFacts(event);
    const problem = isProblem(event);
    const nextStep =
        event.next_step &&
        event.next_step.charAt(0).toUpperCase() + event.next_step.slice(1);
    return (
        <div className="owner-logs-row" data-outcome={event.outcome}>
            <span className="owner-logs-outcome">
                <Icon size={14} aria-hidden="true" />
                {event.outcome}
            </span>
            <div className="owner-logs-event">
                <strong className="owner-logs-title" id={id + "title"}>
                    {title}
                </strong>
                {summary && problem && (
                    <p className="owner-logs-reason">{summary}</p>
                )}
                {nextStep && <p className="owner-logs-next-step">{nextStep}</p>}
                <ul className="owner-logs-facts" role="list">
                    {title !== event.area && (
                        <li className="owner-logs-area">{event.area}</li>
                    )}
                    {summary && !problem && <li>{summary}</li>}
                    {facts.map((fact) => (
                        <li key={fact}>{fact}</li>
                    ))}
                </ul>
            </div>
            <time
                id={id + "time"}
                dateTime={new Date(event.at * 1000).toISOString()}
            >
                {time}
            </time>
            <Button
                className="owner-logs-toggle"
                variant="subtle"
                size="compact-sm"
                rightSection={<ChevronDown size={16} aria-hidden="true" />}
                aria-expanded={open}
                aria-controls={id + "details"}
                aria-describedby={id + "title " + id + "time"}
                onClick={() => setOpen((current) => !current)}
            >
                Details
            </Button>
            <div
                className="owner-logs-details"
                id={id + "details"}
                hidden={!open}
            >
                {open && (
                    <>
                        <dl>
                            {technicalDetails(event).map(([label, value]) => (
                                <div key={label}>
                                    <dt>{label}</dt>
                                    <dd>{value}</dd>
                                </div>
                            ))}
                        </dl>
                        {event.support_text && (
                            <div className="owner-logs-support">
                                <Button
                                    variant="default"
                                    size="compact-sm"
                                    leftSection={
                                        <Copy size={16} aria-hidden="true" />
                                    }
                                    aria-describedby={
                                        id + "title " + id + "time"
                                    }
                                    onClick={() => onCopy(event.support_text!)}
                                >
                                    Copy Support Details
                                </Button>
                                <span>
                                    For a public report. Leaves out names,
                                    links, accounts and the job ID.
                                </span>
                            </div>
                        )}
                    </>
                )}
            </div>
        </div>
    );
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
    const [problemsOnly, setProblemsOnly] = useState(false);
    const [limit, setLimit] = useState(PAGE_SIZE);
    const searchInput = useRef<HTMLInputElement>(null);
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
    const filtering = Boolean(term || area || days || problemsOnly);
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
            (!problemsOnly || isProblem(event)) &&
            event.at * 1000 >= cutoff &&
            (!term || searchText(event).includes(term)),
    );

    return (
        <div className="owner-logs" aria-busy={loading}>
            <div className="owner-logs-toolbar">
                <TextInput
                    ref={searchInput}
                    className="owner-logs-search"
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
                <Checkbox
                    className="owner-logs-problems"
                    label="Problems only"
                    checked={problemsOnly}
                    onChange={(event) => {
                        setProblemsOnly(event.currentTarget.checked);
                        setLimit(PAGE_SIZE);
                    }}
                />
                <Button
                    className="owner-logs-refresh"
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
            <div className="owner-logs-summary">
                <div>
                    {snapshot && (
                        <span role="status">
                            {filtering
                                ? filtered.length +
                                  " of " +
                                  events.length +
                                  " events"
                                : events.length +
                                  (events.length === 1 ? " event" : " events")}
                        </span>
                    )}
                    {filtering && (
                        <Button
                            variant="subtle"
                            size="compact-sm"
                            onClick={() => {
                                setQuery("");
                                setArea("");
                                setDays("");
                                setProblemsOnly(false);
                                setLimit(PAGE_SIZE);
                                searchInput.current?.focus();
                            }}
                        >
                            Clear filters
                        </Button>
                    )}
                </div>
                {oldestEvent != null && (
                    <span>
                        Oldest available event{" "}
                        {dayFormat.format(oldestEvent * 1000)}
                    </span>
                )}
            </div>
            <ErrorNotice message={error} />
            {loading && !snapshot && (
                <p role="status" className="owner-logs-empty">
                    <Spinner />
                    <span>Loading logs…</span>
                </p>
            )}
            {snapshot && !filtered.length && (
                <div role="status" className="owner-logs-empty">
                    <ScrollText size={24} aria-hidden="true" />
                    <strong>
                        {events.length
                            ? "No events match these filters."
                            : "No events have been recorded yet."}
                    </strong>
                    <span>
                        {events.length
                            ? "Choose other filters, or clear them to see every event."
                            : "Uploads, imports, backups and problems appear here. " +
                              "Events stay for up to 30 days."}
                    </span>
                </div>
            )}
            {filtered.length > 0 && (
                <ol
                    className="owner-logs-timeline"
                    role="list"
                    aria-label="Recent events"
                >
                    {filtered.slice(0, limit).map((event, index) => {
                        const day = dayFormat.format(event.at * 1000);
                        const newer = filtered[index - 1];
                        const previous =
                            newer && dayFormat.format(newer.at * 1000);
                        return (
                            <li key={event.event_id}>
                                {day !== previous && (
                                    <h2 className="owner-logs-day">{day}</h2>
                                )}
                                <LogRow
                                    event={event}
                                    time={timeFormat.format(event.at * 1000)}
                                    onCopy={(text) =>
                                        void copySupportDetails(text)
                                    }
                                />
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

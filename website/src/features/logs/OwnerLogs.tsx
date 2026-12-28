import { Button, NativeSelect, Textarea, TextInput } from "@mantine/core";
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
import {
    useCallback,
    useId,
    useMemo,
    useRef,
    useState,
    type ReactNode,
} from "react";
import { errorMessage, request } from "../../shared/api";
import { usePolledResource } from "../../shared/usePolledResource";
import {
    ErrorNotice,
    Modal,
    Spinner,
    ToastNotice,
} from "../../shared/components";
import { getTimezone } from "../../shared/types";
import { foldEvents } from "./foldEvents";
import {
    eventSentences,
    eventTitle,
    isProblem,
    rowFacts,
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
const HOUR_MS = 3600000;
const CODE_LABELS = new Set(["Code", "Error type", "Job ID"]);
const outcomeIcons = {
    Failed: CircleX,
    Warning: TriangleAlert,
    Completed: CircleCheck,
    Cancelled: CircleMinus,
};

type Disclose = {
    /** Prefix of the title and time IDs that tell one button from another. */
    id: string;
    describedBy: string;
    head: ReactNode;
    children: ReactNode;
};

/** A row whose whole surface is the button that opens its details. */
function Disclosure({ id, describedBy, head, children }: Disclose) {
    const [open, setOpen] = useState(false);
    return (
        <>
            <div className="owner-logs-head">
                {head}
                <ChevronDown
                    className="owner-logs-chevron"
                    size={16}
                    aria-hidden="true"
                />
                <button
                    type="button"
                    className="owner-logs-toggle"
                    aria-label="Details"
                    aria-expanded={open}
                    aria-controls={id + "details"}
                    aria-describedby={describedBy}
                    onClick={() => setOpen((current) => !current)}
                />
            </div>
            <div
                className="owner-logs-details"
                id={id + "details"}
                hidden={!open}
            >
                {open && children}
            </div>
        </>
    );
}

function Facts({ facts }: { facts: string[] }) {
    return facts.length ? (
        <ul className="owner-logs-facts" role="list">
            {facts.map((fact) => (
                <li key={fact}>{fact}</li>
            ))}
        </ul>
    ) : null;
}

function EventDetails({
    event,
    describedBy,
    onCopy,
}: {
    event: LogEvent;
    describedBy: string;
    onCopy: (details: string) => void;
}) {
    const sentences = isProblem(event) ? "" : eventSentences(event);
    return (
        <div className="owner-logs-event-details">
            {sentences && <p>{sentences}</p>}
            <Facts facts={rowFacts(event)} />
            <dl>
                {technicalDetails(event).map(([label, value]) => (
                    <div key={label}>
                        <dt>{label}</dt>
                        <dd data-code={CODE_LABELS.has(label) || undefined}>
                            {value}
                        </dd>
                    </div>
                ))}
            </dl>
            {event.support_text && (
                <div className="owner-logs-support">
                    <Button
                        variant="default"
                        size="compact-sm"
                        leftSection={<Copy size={14} aria-hidden="true" />}
                        aria-describedby={describedBy}
                        onClick={() => onCopy(event.support_text!)}
                    >
                        Copy Support Details
                    </Button>
                    <span>
                        For a public report. Leaves out names, links, accounts
                        and the job ID.
                    </span>
                </div>
            )}
        </div>
    );
}

function EventTime({
    event,
    format,
    ...rest
}: {
    event: LogEvent;
    format: Intl.DateTimeFormat;
    id: string;
    className?: string;
}) {
    return (
        <time {...rest} dateTime={new Date(event.at * 1000).toISOString()}>
            {format.format(event.at * 1000)}
        </time>
    );
}

/** One of the equal events that share a row. */
function RepeatedEvent({
    event,
    facts,
    titleId,
    timeFormat,
    onCopy,
}: {
    event: LogEvent;
    facts: string[];
    titleId: string;
    timeFormat: Intl.DateTimeFormat;
    onCopy: (details: string) => void;
}) {
    const id = useId();
    const describedBy = titleId + " " + id + "time";
    return (
        <li>
            <Disclosure
                id={id}
                describedBy={describedBy}
                head={
                    <div className="owner-logs-main">
                        <EventTime
                            id={id + "time"}
                            event={event}
                            format={timeFormat}
                        />
                        <Facts facts={facts} />
                    </div>
                }
            >
                <EventDetails
                    event={event}
                    describedBy={describedBy}
                    onCopy={onCopy}
                />
            </Disclosure>
        </li>
    );
}

function LogRow({
    events,
    timeFormat,
    onCopy,
}: {
    events: LogEvent[];
    timeFormat: Intl.DateTimeFormat;
    onCopy: (details: string) => void;
}) {
    const id = useId();
    const event = events[0]!;
    const Icon = outcomeIcons[event.outcome];
    const title = eventTitle(event);
    const describedBy = id + "title " + id + "time";
    const facts = events.map(rowFacts);
    // A shared row states only what is true for each of its events.
    const shared = facts[0]!.filter((fact) =>
        facts.every((others) => others.includes(fact)),
    );
    const sentences = isProblem(event) ? eventSentences(event) : "";
    return (
        <div className="owner-logs-row" data-outcome={event.outcome}>
            <Disclosure
                id={id}
                describedBy={describedBy}
                head={
                    <>
                        <Icon
                            className="owner-logs-outcome"
                            size={16}
                            aria-hidden="true"
                        />
                        <span className="sr-only">{event.outcome}</span>
                        <div className="owner-logs-main">
                            <strong
                                className="owner-logs-title"
                                id={id + "title"}
                            >
                                {title}
                            </strong>
                            {events.length > 1 && (
                                <span className="owner-logs-count">
                                    <span aria-hidden="true">
                                        ×{events.length}
                                    </span>
                                    <span className="sr-only">
                                        {events.length} times
                                    </span>
                                </span>
                            )}
                            <Facts facts={shared} />
                        </div>
                        <span className="owner-logs-area">
                            {title !== event.area && event.area}
                        </span>
                        <EventTime
                            id={id + "time"}
                            className="owner-logs-time"
                            event={event}
                            format={timeFormat}
                        />
                        {sentences && (
                            <p className="owner-logs-problem">{sentences}</p>
                        )}
                    </>
                }
            >
                {events.length > 1 ? (
                    <ol className="owner-logs-repeats" role="list">
                        {events.map((repeated, index) => (
                            <RepeatedEvent
                                key={repeated.event_id}
                                event={repeated}
                                facts={facts[index]!.filter(
                                    (fact) => !shared.includes(fact),
                                )}
                                titleId={id + "title"}
                                timeFormat={timeFormat}
                                onCopy={onCopy}
                            />
                        ))}
                    </ol>
                ) : (
                    <EventDetails
                        event={event}
                        describedBy={describedBy}
                        onCopy={onCopy}
                    />
                )}
            </Disclosure>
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
    const dayOf = (event: LogEvent) => dayFormat.format(event.at * 1000);
    // All pages fold together, so a longer list never changes the rows above.
    const rows = foldEvents(filtered, dayOf);
    const today = dayFormat.format(now);
    let dayBefore = now;
    // Counting hours finds the day before in every time zone and clock change.
    while (dayFormat.format(dayBefore) === today) dayBefore -= HOUR_MS;
    const dayNames = new Map([
        [today, "Today"],
        [dayFormat.format(dayBefore), "Yesterday"],
    ]);
    const refresh = () => {
        setLoading(true);
        setError("");
        setReload((current) => current + 1);
    };
    const clearFilters = (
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
    );

    return (
        <div className="owner-logs" aria-busy={loading}>
            <div className="owner-logs-toolbar">
                <TextInput
                    ref={searchInput}
                    className="owner-logs-search"
                    classNames={{ input: "owner-logs-search-input" }}
                    aria-label="Search logs"
                    type="search"
                    placeholder="Search Logs"
                    leftSection={<Search size={18} aria-hidden="true" />}
                    value={query}
                    onChange={(event) => {
                        setQuery(event.currentTarget.value);
                        setLimit(PAGE_SIZE);
                    }}
                />
                <div
                    className="owner-logs-scope transfer-filters"
                    role="group"
                    aria-label="Filter Logs"
                >
                    {[false, true].map((problems) => (
                        <button
                            key={String(problems)}
                            type="button"
                            aria-pressed={problemsOnly === problems}
                            onClick={() => {
                                setProblemsOnly(problems);
                                setLimit(PAGE_SIZE);
                            }}
                        >
                            {problems ? "Problems" : "All"}
                        </button>
                    ))}
                </div>
                <NativeSelect
                    aria-label="Area"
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
                    aria-label="Date range"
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
                <button
                    type="button"
                    className="icon-button owner-logs-refresh"
                    aria-label="Refresh"
                    title="Refresh"
                    disabled={loading}
                    onClick={refresh}
                >
                    {loading && snapshot ? (
                        <Spinner />
                    ) : (
                        <RefreshCw size={18} aria-hidden="true" />
                    )}
                </button>
            </div>
            {snapshot && <ErrorNotice message={error} />}
            {!snapshot && error && (
                <div role="alert" className="owner-logs-empty">
                    <TriangleAlert size={24} aria-hidden="true" />
                    <strong>Logs could not be loaded.</strong>
                    <span>{error}</span>
                    <Button variant="default" onClick={refresh}>
                        Try again
                    </Button>
                </div>
            )}
            {!snapshot && !error && (
                <p role="status" className="owner-logs-empty">
                    <Spinner />
                    <span>Loading logs…</span>
                </p>
            )}
            {snapshot && (
                <div className="owner-logs-body">
                    <div
                        className={
                            filtered.length ? "owner-logs-summary" : "sr-only"
                        }
                    >
                        <span role="status">
                            {filtering
                                ? filtered.length +
                                  " of " +
                                  events.length +
                                  " events"
                                : events.length +
                                  (events.length === 1 ? " event" : " events")}
                        </span>
                        {filtering && filtered.length > 0 && clearFilters}
                    </div>
                    {!filtered.length && (
                        <div role="status" className="owner-logs-empty">
                            {events.length ? (
                                <Search size={24} aria-hidden="true" />
                            ) : (
                                <ScrollText size={24} aria-hidden="true" />
                            )}
                            <strong>
                                {events.length
                                    ? "No events match these filters."
                                    : "No events have been recorded yet."}
                            </strong>
                            {events.length ? (
                                clearFilters
                            ) : (
                                <span>
                                    Uploads, imports, backups and problems
                                    appear here. Events stay for up to 30 days.
                                </span>
                            )}
                        </div>
                    )}
                    {rows.length > 0 && (
                        <ol
                            className="owner-logs-timeline"
                            role="list"
                            aria-label="Recent events"
                        >
                            {rows.slice(0, limit).map((row, index) => {
                                const day = dayOf(row.events[0]!);
                                const newer = rows[index - 1]?.events[0];
                                return (
                                    <li key={row.key}>
                                        {day !== (newer && dayOf(newer)) && (
                                            <h2 className="owner-logs-day">
                                                {dayNames.get(day) ?? day}
                                            </h2>
                                        )}
                                        <LogRow
                                            events={row.events}
                                            timeFormat={timeFormat}
                                            onCopy={(text) =>
                                                void copySupportDetails(text)
                                            }
                                        />
                                    </li>
                                );
                            })}
                        </ol>
                    )}
                    {rows.length > limit && (
                        <Button
                            className="owner-logs-more"
                            variant="default"
                            onClick={() =>
                                setLimit((current) => current + PAGE_SIZE)
                            }
                        >
                            Show older events
                        </Button>
                    )}
                    {oldestEvent != null && filtered.length > 0 && (
                        <p className="owner-logs-oldest">
                            Oldest available event{" "}
                            {dayFormat.format(oldestEvent * 1000)}
                        </p>
                    )}
                </div>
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

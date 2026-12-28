import { eventTitle, isProblem, type LogEvent } from "./logEvent";

export interface EventFold {
    /** The oldest event's ID, so that a row stays the same as it grows. */
    key: string;
    /** Equal events, newest first. */
    events: LogEvent[];
}

/** What makes two events equal, or null for an event that keeps its own row. */
function foldKind(event: LogEvent): string | null {
    if (isProblem(event) || event.filename || (event.details?.count ?? 1) > 1)
        return null;
    return JSON.stringify([
        event.area,
        event.outcome,
        event.code,
        eventTitle(event),
        event.connection_position,
        event.details?.account,
    ]);
}

/**
 * Joins equal events that follow each other on one day into one row.
 *
 * A restart always records a stop, a start and a tuning event. So equal System
 * events also join when only other quiet System events lie between them. Problems
 * and files never join anything, and they end every run.
 */
export function foldEvents(
    events: LogEvent[],
    dayOf: (event: LogEvent) => string,
): EventFold[] {
    const folds: EventFold[] = [];
    const joinable = new Map<string, EventFold>();
    let run: string | null = null;
    for (const event of events) {
        const kind = foldKind(event);
        const nextRun =
            kind &&
            dayOf(event) + "\n" + (event.area === "System" ? "System" : kind);
        if (nextRun !== run) joinable.clear();
        run = nextRun;
        const known = kind ? joinable.get(kind) : undefined;
        if (known) {
            known.events.push(event);
            known.key = event.event_id;
            continue;
        }
        const fold = { key: event.event_id, events: [event] };
        folds.push(fold);
        if (kind) joinable.set(kind, fold);
    }
    return folds;
}

import { describe, expect, it } from "vitest";
import { foldEvents } from "./foldEvents";
import type { LogEvent } from "./logEvent";

let id = 0;
function event(summary: string, values: Partial<LogEvent> = {}): LogEvent {
    return {
        event_id: String(++id),
        at: 1_800_000_000 - id,
        area: "System",
        outcome: "Completed",
        summary,
        ...values,
    };
}
const fold = (
    events: LogEvent[],
    dayOf: (event: LogEvent) => string = () => "today",
) => foldEvents(events, dayOf);
const shape = (events: LogEvent[], dayOf?: (event: LogEvent) => string) =>
    fold(events, dayOf).map((row) => [
        row.events[0]!.filename ?? row.events[0]!.summary,
        row.events.length,
    ]);

describe("folding equal events", () => {
    it("joins several restarts into one row for each message", () => {
        const restart = () => [
            event("Tuned."),
            event("Started."),
            event("Stopped."),
        ];
        const events = [...restart(), ...restart(), ...restart()];
        expect(shape(events)).toEqual([
            ["Tuned.", 3],
            ["Started.", 3],
            ["Stopped.", 3],
        ]);
        // Every event is still there, newest first.
        const rows = fold(events);
        expect(rows.flatMap((row) => row.events)).toHaveLength(9);
        expect(rows[0]!.events).toEqual([events[0], events[3], events[6]]);
    });

    it("joins events of other areas only directly after each other", () => {
        const saved = () => event("Saved.", { area: "Settings" });
        const shared = () => event("Shared.", { area: "Sharing" });
        expect(shape([saved(), saved(), shared(), saved()])).toEqual([
            ["Saved.", 2],
            ["Shared.", 1],
            ["Saved.", 1],
        ]);
    });

    it("never joins a problem, and never joins across one", () => {
        const failed = () => event("Started.", { outcome: "Failed" });
        const warned = () => event("Started.", { outcome: "Warning" });
        expect(
            shape([
                event("Started."),
                failed(),
                failed(),
                event("Started."),
                warned(),
                event("Started."),
            ]),
        ).toEqual(Array(6).fill(["Started.", 1]));
    });

    it("keeps files, folders and accounts in their own rows", () => {
        const file = () =>
            event("Uploaded.", { area: "Uploads", filename: "a.txt" });
        const folder = () =>
            event("Uploaded.", { area: "Uploads", details: { count: 4 } });
        const account = (name: string) =>
            event("Connected.", {
                area: "Connections",
                details: { account: name },
            });
        expect(fold([file(), file(), folder(), folder()])).toHaveLength(4);
        expect(
            fold([account("one"), account("two"), account("two")]),
        ).toHaveLength(2);
    });

    it("starts again on another day", () => {
        const events = [event("Started."), event("Started.")];
        const days = new Map([
            [events[0], "today"],
            [events[1], "yesterday"],
        ]);
        expect(shape(events, (row) => days.get(row)!)).toEqual([
            ["Started.", 1],
            ["Started.", 1],
        ]);
    });

    it("keeps the key of a row when a newer equal event arrives", () => {
        const events = [event("Started."), event("Started.")];
        const before = fold(events)[0]!.key;
        expect(fold([event("Started."), ...events])[0]!.key).toBe(before);
    });
});

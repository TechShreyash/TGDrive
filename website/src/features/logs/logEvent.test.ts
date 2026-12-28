import { describe, expect, it } from "vitest";
import {
    eventFacts,
    eventSentences,
    eventTitle,
    isProblem,
    rowFacts,
    searchText,
    technicalDetails,
    type LogEvent,
} from "./logEvent";

function event(values: Partial<LogEvent>): LogEvent {
    return {
        event_id: "1",
        at: 1_800_000_000,
        area: "Uploads",
        outcome: "Completed",
        summary: "The file was uploaded.",
        ...values,
    };
}

describe("a log event", () => {
    it("shows size, destination, duration and speed of an upload", () => {
        const upload = event({
            filename: "film.mkv",
            details: {
                size: 200 * 1024 ** 2,
                seconds: 100,
                destination: "Films",
            },
        });
        expect(eventTitle(upload)).toBe("film.mkv");
        expect(eventFacts(upload)).toEqual([
            "200 MB",
            "To Films",
            "Took 1m 40s",
            "2 MB/s",
        ]);
    });

    it("is about the folder when it holds many files", () => {
        const folder = event({
            summary: "40 files were uploaded.",
            details: { count: 40, destination: "Films", size: 1024 },
        });
        expect(eventTitle(folder)).toBe("Films");
        expect(eventFacts(folder)).toEqual(["1 KB"]);
        expect(technicalDetails(folder)).toContainEqual(["Events", "40"]);
    });

    it("keeps the row short and the full sentences below it", () => {
        const upload = event({ filename: "a.txt", details: { size: 1024 } });
        expect(rowFacts(upload)).toEqual(["1 KB"]);
        expect(eventSentences(upload)).toBe("The file was uploaded.");
        const folder = event({
            summary: "40 files were uploaded.",
            details: { count: 40, destination: "Films" },
        });
        expect(rowFacts(folder)).toEqual(["40 files were uploaded."]);
        expect(eventSentences(folder)).toBe("");
        const cancelled = event({ filename: "a.txt", outcome: "Cancelled" });
        expect(rowFacts(cancelled)).toEqual(["Cancelled"]);
        const failed = event({
            filename: "a.txt",
            outcome: "Failed",
            summary: "The upload failed.",
            next_step: "start a new upload.",
        });
        expect(rowFacts(failed)).toEqual([]);
        expect(eventSentences(failed)).toBe(
            "The upload failed. Start a new upload.",
        );
    });

    it("gives no speed for a failure and calls an outage by its length", () => {
        const failed = event({
            outcome: "Failed",
            details: { size: 1024, seconds: 4 },
        });
        expect(eventFacts(failed)).toEqual(["1 KB", "Took 4s"]);
        const outage = event({ area: "Database", details: { seconds: 300 } });
        expect(eventFacts(outage)).toEqual(["Lasted 5m 0s"]);
    });

    it("still shows an event of an older version", () => {
        const old = event({ summary: undefined, filename: "notes.txt" });
        expect(eventTitle(old)).toBe("notes.txt");
        expect(eventFacts(old)).toEqual([]);
        expect(technicalDetails(old).map(([label]) => label)).toEqual(["Time"]);
        expect(eventTitle(event({ summary: null }))).toBe("Uploads");
    });

    it("finds an event by its visible text and by its job", () => {
        const failed = event({
            outcome: "Failed",
            code: "EMPTY_FILE",
            details: { job: "Job-42", account: "storage-bot-1" },
        });
        for (const term of ["empty_file", "job-42", "storage-bot-1", "failed"])
            expect(searchText(failed)).toContain(term);
        expect(searchText(failed)).not.toContain("undefined");
    });

    it("counts warnings as problems", () => {
        expect(isProblem(event({ outcome: "Warning" }))).toBe(true);
        expect(isProblem(event({ outcome: "Failed" }))).toBe(true);
        expect(isProblem(event({ outcome: "Cancelled" }))).toBe(false);
    });
});

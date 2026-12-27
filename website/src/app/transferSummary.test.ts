import { expect, it } from "vitest";
import type { Transfer } from "../features/transfers/transfers";
import { summarizeTransfers } from "./transferSummary";

const row = (key: string, change: Partial<Transfer>) =>
    ({
        key,
        name: key,
        size: 100,
        state: "uploading",
        destination: "/",
        ...change,
    }) as Transfer;

it("counts work in progress and separates problems started in this browser", () => {
    const summary = summarizeTransfers([
        row("a", { initiatedHere: true, current: 10 }),
        row("b", { state: "processing" as Transfer["state"] }),
        row("c", { state: "error", initiatedHere: true }),
        row("d", { state: "completed", initiatedHere: true }),
    ]);
    expect(summary).toMatchObject({
        activeCount: 2,
        mobileActiveCount: 1,
        mobileUploadIssues: true,
    });
});

it("stays the same while only the progress of an upload changes", () => {
    const before = summarizeTransfers([
        row("a", { initiatedHere: true, current: 10 }),
    ]);
    const after = summarizeTransfers([
        row("a", { initiatedHere: true, current: 90 }),
    ]);
    expect(after).toEqual(before);
});

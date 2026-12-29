import { afterEach, beforeEach, expect, it } from "vitest";
import { setTimezone, type PinConflict } from "../../shared/types";
import { describeConflict } from "./PinConflicts";

const conflict: PinConflict = {
    channel: "main",
    message_id: 77,
    created_at: "2026-12-27T09:14:00Z",
    files: 1234,
    readable: true,
    same_drive: true,
};

beforeEach(() => setTimezone("UTC"));
afterEach(() => setTimezone(""));

it("names the drive, the date and the number of files", () => {
    expect(describeConflict(conflict)).toMatch(
        /^Main channel: a backup of this drive from .*27.*9:14.* with 1,234 files\.$/,
    );
    expect(
        describeConflict({
            ...conflict,
            channel: "backup",
            same_drive: false,
            files: 1,
        }),
    ).toMatch(/^Backup channel: a backup of another drive from .* 1 file\.$/);
});

it("does not invent facts about a backup that it can't open", () => {
    const unreadable = {
        ...conflict,
        readable: false,
        created_at: null,
        files: null,
    };
    expect(describeConflict(unreadable)).toBe(
        "Main channel: a backup that this ENCRYPTION_KEY can't open.",
    );
});

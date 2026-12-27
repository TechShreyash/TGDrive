import { afterEach, describe, expect, it, vi } from "vitest";
import {
    dateTimeInputToISO,
    formatByteProgress,
    formatBytes,
    formatDate,
    formatDateTimeInput,
    formatShortDate,
    formatTimestamp,
    getTimezone,
    setTimezone,
    subscribeTimezone,
    timezoneReady,
} from "./types";

describe("timestamp UTC offsets", () => {
    afterEach(() => setTimezone("UTC"));
    it.each([
        ["UTC", "2026-01-15T12:00:00Z", "UTC", "2026-01-15T12:00"],
        [
            "Asia/Kolkata",
            "2026-01-15T12:00:00Z",
            "UTC+05:30",
            "2026-01-15T17:30",
        ],
        [
            "Asia/Kathmandu",
            "2026-01-15T12:00:00Z",
            "UTC+05:45",
            "2026-01-15T17:45",
        ],
        [
            "America/New_York",
            "2026-01-15T12:00:00Z",
            "UTC-05:00",
            "2026-01-15T07:00",
        ],
        [
            "America/New_York",
            "2026-07-15T12:00:00Z",
            "UTC-04:00",
            "2026-07-15T08:00",
        ],
    ])(
        "labels %s without changing its local time",
        (zone, instant, offset, local) => {
            setTimezone(zone);
            expect(formatTimestamp(instant)).toContain(offset);
            expect(formatTimestamp(instant)).not.toContain("GMT");
            expect(formatDateTimeInput(instant)).toBe(local);
        },
    );
});

describe("date formatters", () => {
    const originalZone = getTimezone();
    afterEach(() => setTimezone(originalZone));

    it("reuses formatters for every row and rebuilds them for a new timezone", () => {
        setTimezone("UTC");
        const instant = "2026-01-15T22:00:00Z";
        const utc = [
            formatDate(instant),
            formatShortDate(instant),
            formatTimestamp(instant),
        ];
        const constructor = vi.spyOn(Intl, "DateTimeFormat");
        try {
            for (let row = 0; row < 100; row++) {
                expect(formatDate(instant)).toBe(utc[0]);
                expect(formatShortDate(instant)).toBe(utc[1]);
                expect(formatTimestamp(instant)).toBe(utc[2]);
            }
            expect(constructor).not.toHaveBeenCalled();
        } finally {
            constructor.mockRestore();
        }
        setTimezone("Asia/Kolkata");
        expect(formatDate(instant)).not.toBe(utc[0]);
        expect(formatTimestamp(instant)).toContain("UTC+05:30");
    });

    it("uses the browser's timezone until the server names one", () => {
        const local = new Intl.DateTimeFormat().resolvedOptions().timeZone;
        setTimezone("UTC");
        const changed = vi.fn();
        const unsubscribe = subscribeTimezone(changed);
        for (const unusable of ["", "Not/AZone"]) {
            setTimezone(unusable);
            expect(getTimezone()).toBe(local);
            expect(timezoneReady()).toBe(false);
        }
        expect(changed).toHaveBeenCalledTimes(1);
        setTimezone("Asia/Kathmandu");
        expect(timezoneReady()).toBe(true);
        expect(changed).toHaveBeenCalledTimes(2);
        unsubscribe();
    });
});

describe("byte formatting", () => {
    it("preserves units, precision and invalid values without rebuilding formatters", () => {
        const number = new Intl.NumberFormat(undefined, {
            maximumFractionDigits: 2,
        });
        const constructor = vi.spyOn(Intl, "NumberFormat");
        try {
            expect(formatBytes(0)).toBe("0 B");
            expect(formatBytes(1023)).toBe(number.format(1023) + " B");
            expect(formatBytes(1536)).toBe(number.format(1.5) + " KB");
            expect(formatBytes(1024 ** 5)).toBe(number.format(1024) + " TB");
            expect(formatByteProgress(1536, 2048)).toBe(
                number.format(1.5) + " / 2 KB",
            );
            for (const value of [undefined, -1, NaN, Infinity])
                expect(formatBytes(value)).toBe("—");
            expect(constructor).not.toHaveBeenCalled();
        } finally {
            constructor.mockRestore();
        }
    });
});

describe("instance timezone expiry inputs", () => {
    const originalZone = getTimezone();
    afterEach(() => setTimezone(originalZone));

    it.each([
        ["UTC", "2030-01-15T18:00", "2030-01-15T18:00:00.000Z"],
        ["Asia/Kolkata", "2030-01-15T18:00", "2030-01-15T12:30:00.000Z"],
        ["Asia/Kathmandu", "2030-01-15T18:00", "2030-01-15T12:15:00.000Z"],
        ["UTC", "9999-12-31T18:00", "9999-12-31T18:00:00.000Z"],
        ["America/New_York", "2030-03-10T03:30", "2030-03-10T07:30:00.000Z"],
        ["America/New_York", "2030-11-03T02:30", "2030-11-03T07:30:00.000Z"],
    ])("round-trips %s wall time %s", (zone, input, expected) => {
        setTimezone(zone);
        expect(dateTimeInputToISO(input)).toBe(expected);
        expect(formatDateTimeInput(expected)).toBe(input);
        expect(formatDateTimeInput(Date.parse(expected) / 1000)).toBe(input);
    });
    it.each([
        ["America/New_York", "2030-03-10T02:30"],
        ["America/New_York", "2030-11-03T01:30"],
        ["Australia/Lord_Howe", "2030-10-06T02:15"],
        ["Australia/Lord_Howe", "2030-04-07T01:45"],
    ])("rejects a DST gap or fold in %s at %s", (zone, input) => {
        setTimezone(zone);
        expect(() => dateTimeInputToISO(input)).toThrow(/clocks change/);
    });
    it.each([
        "2030-02-30T18:00",
        "2030-13-01T00:00",
        "2030-01-15T24:00",
        "2030-01-15T18:00:37",
        "0000-01-01T00:00",
        "not a date",
        "",
    ])("rejects invalid minute input %s", (input) => {
        expect(() => dateTimeInputToISO(input)).toThrow(/valid expiry/);
    });
    it("formats repeated wall times without changing their stored seconds", () => {
        setTimezone("America/New_York");
        expect(formatDateTimeInput("2030-11-03T05:30:37Z")).toBe(
            "2030-11-03T01:30",
        );
        expect(formatDateTimeInput("2030-11-03T06:30:37Z")).toBe(
            "2030-11-03T01:30",
        );
        expect(formatDateTimeInput(null)).toBe("");
        expect(formatDateTimeInput("invalid")).toBe("");
    });
});

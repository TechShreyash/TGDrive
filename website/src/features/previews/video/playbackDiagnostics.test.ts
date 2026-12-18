import { describe, expect, it } from "vitest";
import {
    playbackDeliveryStatus,
    playbackFileStatusUrl,
    playbackWaitMessage,
} from "./PlaybackStatusEngine";

describe("playback wait evidence", () => {
    it("looks up the authorized range request without forwarding unrelated query parameters", () => {
        const origin = "https://drive.example";
        expect(
            playbackFileStatusUrl(
                "/file?path=%2Fid&auth=share&request_id=viewer&preview=1",
                origin,
            ),
        ).toBe("/api/v1/file-status?path=%2Fid&request_id=viewer&auth=share");
        expect(
            playbackFileStatusUrl(
                "https://other.example/file?path=id&request_id=viewer",
                origin,
            ),
        ).toBeNull();
    });

    it("recognizes an active queue and drops an expired queue-full response", () => {
        const retry = { phase: "retry_wait", code: "TELEGRAM_QUEUE_FULL" };
        expect(playbackDeliveryStatus({ phase: "waiting_for_telegram" })).toBe(
            "telegram-queue",
        );
        expect(playbackDeliveryStatus({ ...retry, retry_after: 3 })).toBe(
            "telegram-busy",
        );
        expect(playbackDeliveryStatus({ ...retry, retry_after: 0 })).toBeNull();
        expect(playbackDeliveryStatus({ phase: "receiving" })).toBeNull();
    });

    it("requires data around the playhead before attributing a wait to decoding", () => {
        const buffer = {
            ranges: [{ start: 2, end: 12 }],
            received: 100,
            bytesPerSecond: 20,
            measured: true,
            decodedSeconds: 0,
            decodeBound: true,
            deliveryWaiting: false,
            softwareDecoding: true,
            renderContended: false,
        };
        const wait = {
            offline: false,
            delivery: null,
            bufferingWithoutError: true,
            buffer,
        };
        expect(playbackWaitMessage({ ...wait, position: 1 })).toBeNull();
        expect(playbackWaitMessage({ ...wait, position: 4 })).toContain(
            "decoding",
        );
        expect(
            playbackWaitMessage({
                ...wait,
                position: 4,
                buffer: { ...buffer, deliveryWaiting: true },
            }),
        ).toBeNull();
        expect(
            playbackWaitMessage({ ...wait, position: 4, offline: true }),
        ).toContain("offline");
        expect(
            playbackWaitMessage({
                ...wait,
                position: 4,
                delivery: "telegram-queue",
            }),
        ).toBe("Waiting for a Telegram download slot.");
        expect(
            playbackWaitMessage({
                ...wait,
                position: 4,
                buffer: { ...buffer, httpFailure: 503 },
            }),
        ).toBe("The server returned an error while delivering video data.");
    });

    it("prefers measured rendering delays and keeps delivery evidence authoritative", () => {
        const buffer = {
            ranges: [{ start: 2, end: 12 }],
            received: 100,
            bytesPerSecond: 0,
            measured: true,
            decodedSeconds: 0,
            decodeBound: false,
            deliveryWaiting: false,
            softwareDecoding: false,
            renderContended: true,
        };
        const wait = {
            offline: false,
            delivery: null,
            bufferingWithoutError: true,
            position: 4,
            buffer,
        };
        expect(playbackWaitMessage(wait)).toBe(
            "This browser is taking longer to display video frames.",
        );
        expect(
            playbackWaitMessage({ ...wait, bufferingWithoutError: false }),
        ).toBeNull();
        expect(
            playbackWaitMessage({
                ...wait,
                buffer: { ...buffer, renderContended: false },
            }),
        ).toBe("Waiting for the next video frame…");
        expect(
            playbackWaitMessage({
                ...wait,
                buffer: { ...buffer, deliveryWaiting: true },
            }),
        ).toBeNull();
        expect(
            playbackWaitMessage({
                ...wait,
                buffer: { ...buffer, httpFailure: 503 },
            }),
        ).toBe("The server returned an error while delivering video data.");
        expect(
            playbackWaitMessage({
                ...wait,
                buffer: { ...buffer, httpFailure: 408 },
            }),
        ).toBeNull();
    });
});

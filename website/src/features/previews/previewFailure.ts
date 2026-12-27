import { ApiError } from "../../shared/api";
import {
    FILE_MISSING,
    publicMediaFailure,
    QUEUE_FULL,
    TELEGRAM_BUSY,
} from "../shares/shareOutcome";
import type { FileRequestStatus } from "./fileRequestStatus";

/** Errors that another try cannot fix: only the original file can help. */
export const CANNOT_DISPLAY = 415;
const CONNECTION_LOST =
    "Could not reach TGDrive. Check your connection and try again.";

export function cannotDisplay(message: string): ApiError {
    return new ApiError(message, CANNOT_DISPLAY);
}

/** For a request that failed without an answer. Browsers word this differently. */
export function connectionLost(): ApiError {
    return new ApiError(CONNECTION_LOST);
}

/**
 * How every viewer ends after a failure:
 * - retry: Telegram or the connection is unavailable. Try again, or download.
 * - unsupported: this browser or device cannot show the file. Download it.
 * - password, unavailable: access ended. Nothing may be downloaded.
 */
export type PreviewFailure = {
    kind: "retry" | "unsupported" | "password" | "unavailable";
    message: string;
};

export function previewFailure(error: unknown, auth: string): PreviewFailure {
    if (auth) return publicMediaFailure(error);
    if (!(error instanceof ApiError))
        return { kind: "retry", message: CONNECTION_LOST };
    return {
        kind: [413, 415, 422].includes(error.status) ? "unsupported" : "retry",
        message: error.code === QUEUE_FULL ? TELEGRAM_BUSY : error.message,
    };
}

/**
 * Why an image or audio element failed. The element does not say, so this uses
 * what the server knows about the requests of this viewer.
 */
export function mediaElementError(
    status: FileRequestStatus,
    networkFailed: boolean,
): ApiError {
    if (status.code === QUEUE_FULL)
        return new ApiError(TELEGRAM_BUSY, 503, QUEUE_FULL);
    if (status.code === FILE_MISSING)
        return new ApiError(
            status.detail || "This file is missing from Telegram.",
            404,
            FILE_MISSING,
        );
    if (status.phase === "error")
        return new ApiError(
            "Telegram could not deliver this file. Try again in a moment.",
            502,
        );
    if (networkFailed || !status.started) return connectionLost();
    return cannotDisplay(
        "This browser cannot show this file. Download the original to open it on your device.",
    );
}

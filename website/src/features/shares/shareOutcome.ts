import { ApiError } from "../../shared/api";

/** The server's code for a stored file that Telegram no longer has. */
export const FILE_MISSING = "TELEGRAM_FILE_MISSING";
/** The server's code for a full Telegram download queue. */
export const QUEUE_FULL = "TELEGRAM_QUEUE_FULL";
export const TELEGRAM_BUSY =
    "Telegram's waiting queue is full. Try again in a moment.";

export function publicShareFailure(error: unknown) {
    if (error instanceof ApiError) {
        if (error.code === "SHARE_PASSWORD_REQUIRED")
            return {
                kind: "password",
                message: "This link requires a password.",
            } as const;
        if ([401, 403, 404, 410].includes(error.status))
            return {
                kind: "unavailable",
                message:
                    "This link has expired, was revoked, or is not valid. Ask the owner for a new link.",
            } as const;
    }
    if (error instanceof ApiError && error.status === 429)
        return {
            kind: "retry",
            message: "This page is busy right now. Try again in a moment.",
        } as const;
    if (error instanceof ApiError && error.code === "SEARCH_TOO_SLOW")
        return { kind: "retry", message: error.message } as const;
    return {
        kind: "retry",
        message:
            "The shared item could not load. Check your connection and try again.",
    } as const;
}

/**
 * A valid link can still point to a file that Telegram no longer has, or that
 * this browser cannot show. Server details stay with the owner.
 */
export function publicMediaFailure(error: unknown) {
    if (
        !(error instanceof ApiError) ||
        error.code === "SHARE_PASSWORD_REQUIRED"
    )
        return publicShareFailure(error);
    if (error.code === FILE_MISSING)
        return {
            kind: "retry",
            message:
                "This file is unavailable right now. Ask the person who shared it to restore it.",
        } as const;
    if (error.code === QUEUE_FULL)
        return { kind: "retry", message: TELEGRAM_BUSY } as const;
    if ([413, 415, 422].includes(error.status))
        return {
            kind: "unsupported",
            message:
                "This file cannot be shown here. Download the original to open it on your device.",
        } as const;
    return publicShareFailure(error.status === 404 ? null : error);
}

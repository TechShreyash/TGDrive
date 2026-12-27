import { ApiError } from "../../shared/api";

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

/** A valid link can still point to a missing Telegram object or variant. */
export function publicMediaFailure(error: unknown) {
    return publicShareFailure(
        error instanceof ApiError &&
            error.status === 404 &&
            error.code !== "SHARE_PASSWORD_REQUIRED"
            ? null
            : error,
    );
}

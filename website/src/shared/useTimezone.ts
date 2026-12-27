import { useSyncExternalStore } from "react";
import { getTimezone, subscribeTimezone, timezoneReady } from "./types";

/** The drive's timezone, and whether the server has confirmed it yet. */
export function useTimezone(): { timezone: string; ready: boolean } {
    const timezone = useSyncExternalStore(
        subscribeTimezone,
        getTimezone,
        getTimezone,
    );
    const ready = useSyncExternalStore(
        subscribeTimezone,
        timezoneReady,
        timezoneReady,
    );
    return { timezone, ready };
}

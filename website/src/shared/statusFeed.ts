import type { ServerStatus } from "./types";

const listeners = new Set<(status: ServerStatus) => void>();

/** Hand a status reading to every reader, so one request serves them all. */
export function publishStatus(status: ServerStatus) {
    for (const listener of listeners) listener(status);
}

export function subscribeStatus(listener: (status: ServerStatus) => void) {
    listeners.add(listener);
    return () => {
        listeners.delete(listener);
    };
}

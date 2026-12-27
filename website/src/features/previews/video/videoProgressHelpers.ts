import { readLocalVideoPositions } from "../localProgressBackend";
import {
    MAX_SUMMARY_FILES,
    VIDEO_POSITION_CHANGED,
    defaultProgressTransport,
    parseVideoPosition,
    validFileId,
    type LocalProgressScope,
    type ProgressTransport,
    type ReaderProgressMode,
    type VideoPosition,
} from "../progressSchema";

export { VIDEO_POSITION_CHANGED, readLocalVideoPositions };
export type { VideoPosition };

export interface VideoPositionChange {
    fileId: string;
    mode: "server" | LocalProgressScope;
    position: VideoPosition;
}

export function formatVideoTime(seconds: number): string {
    const whole = Math.floor(Math.max(0, seconds));
    const hours = Math.floor(whole / 3600);
    const minutes = Math.floor((whole % 3600) / 60);
    const remaining = String(whole % 60).padStart(2, "0");
    return hours > 0
        ? `${hours}:${String(minutes).padStart(2, "0")}:${remaining}`
        : `${minutes}:${remaining}`;
}

export function savedVideoResumeTime(time: number, duration: number): number {
    return Number.isFinite(time) &&
        Number.isFinite(duration) &&
        duration > 0 &&
        time > 2 &&
        duration - time > 2
        ? time
        : 0;
}

export function videoPositionChange(event: Event): VideoPositionChange | null {
    try {
        if (!(event instanceof CustomEvent)) return null;
        const value = event.detail;
        if (
            !value ||
            typeof value !== "object" ||
            Array.isArray(value) ||
            !validFileId(value.fileId) ||
            !["server", "share", "demo"].includes(value.mode)
        )
            return null;
        const saved = parseVideoPosition(value.position);
        return saved
            ? { fileId: value.fileId, mode: value.mode, position: saved }
            : null;
    } catch {
        return null;
    }
}

export async function loadServerVideoPositions(
    fileIds: string[],
    signal: AbortSignal,
    transport: ProgressTransport = defaultProgressTransport,
): Promise<Record<string, VideoPosition>> {
    const ids = new Set(fileIds);
    if (ids.size > MAX_SUMMARY_FILES)
        throw new Error("Video progress summaries are limited to 128 files.");
    const result = await transport.summaries("video", [...ids], signal);
    if (
        !result.progress ||
        typeof result.progress !== "object" ||
        Array.isArray(result.progress)
    )
        throw new Error("Saved video positions could not be verified.");
    return Object.fromEntries(
        Object.entries(result.progress).map(([id, value]) => {
            const row = parseVideoPosition(value);
            if (!ids.has(id) || !row)
                throw new Error("Saved video positions could not be verified.");
            return [id, row];
        }),
    );
}

/**
 * Each save by the owner takes the database's only write lane for a moment.
 * Pausing, seeking and closing save at once, so a crash loses little.
 */
export function videoSaveIntervalMs(mode: ReaderProgressMode | null): number {
    return mode === "server" ? 30_000 : 5_000;
}

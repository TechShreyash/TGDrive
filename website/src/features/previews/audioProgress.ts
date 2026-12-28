import {
    createReaderProgress,
    type ReaderProgress,
    type ReaderProgressMode,
} from "./ReaderProgress";
import {
    savedVideoResumeTime,
    videoSaveIntervalMs,
} from "./video/videoProgressHelpers";

/** The part of an audio element that saving and resuming needs. */
export type AudioClock = EventTarget & {
    currentTime: number;
    readonly duration: number;
    readonly ended: boolean;
    readonly paused: boolean;
};

/** `applied` is false while the listener still has to choose. */
export interface AudioResume {
    time: number;
    applied: boolean;
}

export interface AudioProgress {
    /** Go to a saved position that arrived after the listener pressed play. */
    continueSaved(): void;
    /** Leave that position and save from here. */
    keepPlaying(): void;
    /** Play from the beginning and forget the saved position. */
    startOver(): void;
    dispose(): void;
}

export function trackAudioProgress(
    audio: AudioClock,
    {
        fileId,
        mode,
        onResume,
        onProblem,
        now = () => performance.now(),
        createProgress = createReaderProgress,
        page = window,
    }: {
        fileId: string;
        mode: ReaderProgressMode | null;
        onResume: (resume: AudioResume | null) => void;
        onProblem: (message: string) => void;
        now?: () => number;
        createProgress?: typeof createReaderProgress;
        page?: EventTarget;
    },
): AudioProgress {
    const progress: ReaderProgress<"video"> = createProgress({
        fileId,
        kind: "video",
        media: "audio",
        mode,
        onProblem,
    });
    const loading = new AbortController();
    let loaded = false;
    let saved: number | null = null;
    /** Nothing is saved before the stored position was read and answered. */
    let ready = false;
    // Who may save where can become known after playback started.
    let played = !audio.paused;
    let moved = !played && audio.currentTime > 0;
    let offered = false;
    let ownSeek: number | null = null;
    let lastSaved = -Infinity;
    let last: { position_seconds: number; duration_seconds: number } | null =
        null;

    const snapshot = () => {
        const { currentTime, duration } = audio;
        if (Number.isFinite(duration) && duration > 0)
            last = {
                position_seconds: audio.ended
                    ? 0
                    : Math.min(Math.max(0, currentTime), duration),
                duration_seconds: duration,
            };
        return last;
    };
    const save = (force = false) => {
        if (!ready || !(played || moved) || ownSeek !== null) return;
        if (!force && now() - lastSaved < videoSaveIntervalMs(mode)) return;
        const value = snapshot();
        if (!value) return;
        lastSaved = now();
        void progress.save(value);
    };
    const accept = () => {
        ready = true;
        offered = false;
        saved = null;
        if (played || (moved && mode !== "server")) {
            void progress.start();
            // A jump made before saving was possible is not lost.
            if (moved) save(true);
        }
    };
    const seek = (time: number) => {
        ownSeek = time;
        audio.currentTime = time;
    };
    const decide = () => {
        if (!loaded || ready || offered) return;
        if (moved || saved === null) return accept();
        // The length arrives with the file, often after the position.
        if (!(audio.duration > 0)) return;
        const time = savedVideoResumeTime(saved, audio.duration);
        if (time === 0) return accept();
        if (played) {
            // Never jump away from what the listener already hears.
            offered = true;
            onResume({ time, applied: false });
            return;
        }
        seek(time);
        accept();
        onResume({ time, applied: true });
    };

    const listeners: [EventTarget, string, (event: Event) => void][] = [
        [audio, "loadedmetadata", decide],
        [audio, "durationchange", decide],
        [
            audio,
            "play",
            () => {
                played = true;
                progress.observeActivation();
                if (ready) void progress.start();
                else decide();
            },
        ],
        [
            audio,
            "seeking",
            () => {
                if (
                    ownSeek !== null &&
                    Math.abs(audio.currentTime - ownSeek) < 0.5
                )
                    return;
                ownSeek = null;
                moved = true;
                if (offered) accept();
                else decide();
                onResume(null);
            },
        ],
        [
            audio,
            "seeked",
            () => {
                const own = ownSeek !== null;
                ownSeek = null;
                // Opening a file must not change its saved position.
                if (!own) save(true);
            },
        ],
        [audio, "timeupdate", () => save()],
        [audio, "pause", () => save(true)],
        [audio, "ended", () => save(true)],
        [page, "visibilitychange", () => save(true)],
        [
            page,
            "pagehide",
            (event) => {
                progress.pagehide(
                    (event as PageTransitionEvent).persisted,
                    closing(),
                );
            },
        ],
    ];
    const closing = () =>
        (ready && (played || moved) && snapshot()) || undefined;
    for (const [target, type, listener] of listeners)
        target.addEventListener(type, listener);

    if (played) progress.observeActivation();
    if (mode !== null && mode !== "unavailable")
        progress.load(loading.signal).then(
            (position) => {
                if (loading.signal.aborted) return;
                loaded = true;
                saved = position?.position_seconds ?? null;
                decide();
            },
            () => {
                if (!loading.signal.aborted)
                    onProblem(
                        "Saved audio progress is unavailable. Playback still works; your saved position is unchanged.",
                    );
            },
        );

    return {
        continueSaved() {
            if (!offered || saved === null) return;
            const time = savedVideoResumeTime(saved, audio.duration);
            seek(time);
            accept();
            onResume({ time, applied: true });
        },
        keepPlaying() {
            if (!offered) return;
            accept();
            onResume(null);
            save(true);
        },
        startOver() {
            seek(0);
            ownSeek = null;
            moved = true;
            progress.observeActivation(true);
            accept();
            void progress.start();
            onResume(null);
            save(true);
        },
        dispose() {
            // The element forgets its position as soon as its source goes.
            progress.close(closing());
            loading.abort();
            for (const [target, type, listener] of listeners)
                target.removeEventListener(type, listener);
        },
    };
}

import { ApiError, request } from "../../shared/api";

const closingSaves = new Map<string, Promise<void>>();

function validGeneration(value: unknown): value is string {
    return typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
}

export async function waitForProgressSave(url: string, signal: AbortSignal) {
    await closingSaves.get(url);
    signal.throwIfAborted();
}

/** Ordered saves shared by the video and PDF readers; closing is terminal. */
export function createOrderedProgressWriter<Snapshot extends object>(
    url: string,
    validate: (value: unknown) => unknown,
    kind: "video" | "pdf",
    onProblem: (message: string) => void,
    onSaved?: (value: unknown) => void,
    observedGeneration?: string | null,
) {
    let generationRead: AbortController | undefined;
    const prefix = kind.toUpperCase() + "_PROGRESS_";
    const subject = kind === "video" ? "video" : "PDF";
    const sessionName = kind === "video" ? "playback" : "reading";
    const activity = kind === "video" ? "Playback" : "Reading";
    let session: { session_id: string; save_interval_seconds: number } | null =
        null;
    let generation = observedGeneration;
    let generationProblem: unknown;
    let activation: { generation: string | null | undefined } | null = null;
    let attempted = false;
    let beginning: Promise<void> | null = null;
    let writing: Promise<void> | null = null;
    let latest: Snapshot | null = null;
    let latestKey: string | null = null;
    let sequence = 0;
    let nextSaveAt = 0,
        closed = false,
        stopped = false,
        dirty = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const problem = (cause: unknown) => {
        const conflict =
            cause instanceof ApiError &&
            [prefix + "SESSION_CHANGED", prefix + "SEQUENCE_STALE"].includes(
                cause.code,
            );
        if (
            cause instanceof ApiError &&
            [401, 403, 404, 409, 410].includes(cause.status)
        )
            stopped = true;
        if (cause instanceof ApiError && cause.status === 429)
            nextSaveAt = Math.max(
                nextSaveAt,
                performance.now() + Math.max(1, cause.retryAfter) * 1000,
            );
        if (!closed)
            onProblem(
                conflict
                    ? cause instanceof ApiError &&
                      cause.code === prefix + "SEQUENCE_STALE"
                        ? `A newer ${subject} position is already saved. Reopen this ${subject} to save from here.`
                        : `Another ${sessionName} session has newer ${subject} progress. Reopen this ${subject} to save from here.`
                    : `${kind === "video" ? "Video" : "PDF"} progress could not be saved to the server. ${activity} still works; reopen this ${subject} to reload saved progress.`,
            );
    };
    const put = async (final: boolean) => {
        if (!session || !latest || stopped) return;
        const result = await request<{ progress: unknown }>(
            url,
            {
                session_id: session.session_id,
                sequence: ++sequence,
                ...latest,
                final,
            },
            { method: "PUT", keepalive: final, notifySessionExpiry: false },
        );
        const saved = validate(result.progress);
        onSaved?.(saved);
        if (!closed) onProblem("");
    };
    const schedule = () => {
        if (
            closed ||
            stopped ||
            !session ||
            !latest ||
            writing ||
            timer ||
            !dirty
        )
            return;
        const remaining = nextSaveAt - performance.now();
        if (remaining > 0) {
            timer = setTimeout(() => {
                timer = undefined;
                schedule();
            }, remaining);
            return;
        }
        dirty = false;
        writing = put(false)
            .catch(problem)
            .finally(() => {
                writing = null;
                nextSaveAt = Math.max(
                    nextSaveAt,
                    performance.now() + session!.save_interval_seconds * 1000,
                );
                schedule();
            });
    };
    const refreshGeneration = () => {
        if (closed || stopped || beginning || session) return;
        generationRead?.abort();
        const controller = new AbortController();
        generationRead = controller;
        void request<{ generation: string | null }>(
            url + "/session",
            undefined,
            {
                cache: "no-store",
                signal: controller.signal,
                notifySessionExpiry: false,
            },
        )
            .then((result) => {
                if (closed || stopped || controller.signal.aborted) return;
                if (
                    result.generation !== null &&
                    !validGeneration(result.generation)
                )
                    throw new Error(
                        "The progress generation could not be verified.",
                    );
                generation = result.generation;
                generationProblem = undefined;
            })
            .catch((cause) => {
                if (!controller.signal.aborted) generationProblem = cause;
            });
    };
    const onVisibility = () => {
        if (!document.hidden) refreshGeneration();
    };
    if (typeof window !== "undefined")
        window.addEventListener("focus", refreshGeneration);
    if (typeof document !== "undefined")
        document.addEventListener("visibilitychange", onVisibility);
    if (generation === undefined) refreshGeneration();

    const begin = () => {
        if (!activation || beginning || closed || stopped) return;
        const expected = activation.generation;
        activation = null;
        attempted = true;
        // Later observations may support a new explicit choice, not this intent.
        if (expected === undefined) {
            problem(generationProblem);
            return;
        }
        generationRead?.abort();
        beginning = request<{
            session_id: string;
            generation: string;
            progress: unknown;
            save_interval_seconds: number;
        }>(
            url + "/session",
            { expected_generation: expected },
            { method: "POST", keepalive: true, notifySessionExpiry: false },
        )
            .then((result) => {
                if (
                    !validGeneration(result.generation) ||
                    !/^[A-Za-z0-9_-]{32}$/.test(result.session_id) ||
                    !Number.isFinite(result.save_interval_seconds) ||
                    result.save_interval_seconds <= 0
                )
                    throw new Error(
                        `The ${subject} progress session could not be verified.`,
                    );
                validate(result.progress);
                session = result;
                generation = result.generation;
                schedule();
            })
            .catch(problem);
    };
    return {
        get generation() {
            return generation;
        },
        get closed() {
            return closed;
        },
        observeActivation(explicit = false) {
            if (closed || stopped || beginning || session) return;
            if (explicit || (!activation && !attempted))
                activation = { generation };
        },
        start() {
            begin();
        },
        save(value: Snapshot) {
            if (closed) return;
            const key = JSON.stringify(value);
            if (key === latestKey) return;
            latest = value;
            latestKey = key;
            dirty = true;
            schedule();
        },
        close() {
            if (closed) return;
            closed = true;
            generationRead?.abort();
            if (typeof window !== "undefined")
                window.removeEventListener("focus", refreshGeneration);
            if (typeof document !== "undefined")
                document.removeEventListener("visibilitychange", onVisibility);
            clearTimeout(timer);
            if (!latest || !beginning) return;
            const finish = (async () => {
                await beginning;
                await writing;
                await put(true);
            })()
                .catch(problem)
                .finally(() => {
                    if (closingSaves.get(url) === finish)
                        closingSaves.delete(url);
                });
            closingSaves.set(url, finish);
        },
    };
}

import { ApiError } from "../../shared/api";
import {
    dispatchVideoPosition,
    parsePosition,
    validGeneration,
    validSessionId,
    validateSnapshot,
    type BrowserStoragePort,
    type ProgressStrategy,
    type ProgressTransport,
    type ReaderKind,
    type ReaderPosition,
    type ReaderSnapshot,
} from "./progressSchema";

const closingSaves = new Map<string, Promise<void>>();

function closingSaveKey(fileId: string, kind: ReaderKind): string {
    return kind + ":" + fileId;
}

async function waitForProgressSave(
    fileId: string,
    kind: ReaderKind,
    signal: AbortSignal,
): Promise<void> {
    await closingSaves.get(closingSaveKey(fileId, kind));
    signal.throwIfAborted();
}

interface ServerWriterState<K extends ReaderKind> {
    session: { session_id: string; save_interval_seconds: number } | null;
    activation: { generation: string | null | undefined } | null;
    attempted: boolean;
    beginning: Promise<void> | null;
    writing: Promise<void> | null;
    latest: ReaderSnapshot<K> | null;
    latestKey: string | null;
    sequence: number;
    nextSaveAt: number;
    closed: boolean;
    dirty: boolean;
    timer: ReturnType<typeof setTimeout> | undefined;
}

export function createServerProgressBackend<K extends ReaderKind>(options: {
    fileId: string;
    kind: K;
    media?: "video" | "audio";
    onProblem: (message: string) => void;
    observedGeneration?: string | null;
    transport: ProgressTransport;
    storagePort: BrowserStoragePort;
}): ProgressStrategy<K> {
    const {
        fileId,
        kind,
        media = "video",
        onProblem,
        observedGeneration,
        transport,
        storagePort,
    } = options;

    const subject = kind === "video" ? media : "PDF";
    const title = { video: "Video", audio: "Audio", PDF: "PDF" }[subject];
    const file = subject === "audio" ? "file" : subject;
    const sessionName = kind === "video" ? "playback" : "reading";
    const activity = kind === "video" ? "Playback" : "Reading";
    const prefix = kind.toUpperCase() + "_PROGRESS_";

    let disposed = false;
    let generation = observedGeneration;
    let generationProblem: unknown;
    let generationRead: AbortController | undefined;
    let stopped = false;
    let activeWriter: ServerWriterState<K> | null = null;

    const createWriterState = (): ServerWriterState<K> => ({
        session: null,
        activation: null,
        attempted: false,
        beginning: null,
        writing: null,
        latest: null,
        latestKey: null,
        sequence: 0,
        nextSaveAt: 0,
        closed: false,
        dirty: false,
        timer: undefined,
    });

    const ensureWriter = (): ServerWriterState<K> => {
        activeWriter ??= createWriterState();
        return activeWriter;
    };

    const reportProblem = (cause: unknown, suppressIfClosed: boolean) => {
        const apiError = cause instanceof ApiError ? cause : null;
        const conflict =
            apiError !== null &&
            [prefix + "SESSION_CHANGED", prefix + "SEQUENCE_STALE"].includes(
                apiError.code,
            );
        if (
            apiError !== null &&
            [401, 403, 404, 409, 410].includes(apiError.status)
        )
            stopped = true;
        if (apiError !== null && apiError.status === 429 && activeWriter)
            activeWriter.nextSaveAt = Math.max(
                activeWriter.nextSaveAt,
                storagePort.monotonicNowMs() +
                    Math.max(1, apiError.retryAfter) * 1000,
            );
        if (!suppressIfClosed && !disposed)
            onProblem(
                conflict
                    ? apiError?.code === prefix + "SEQUENCE_STALE"
                        ? `A newer ${subject} position is already saved. Reopen this ${file} to save from here.`
                        : `Another ${sessionName} session has newer ${subject} progress. Reopen this ${file} to save from here.`
                    : `${title} progress could not be saved to the server. ${activity} still works; reopen this ${file} to reload saved progress.`,
            );
    };

    const put = async (writer: ServerWriterState<K>, final: boolean) => {
        if (!writer.session || !writer.latest || stopped) return;
        const result = await transport.save(
            fileId,
            kind,
            {
                session_id: writer.session.session_id,
                sequence: ++writer.sequence,
                ...writer.latest,
                final,
            },
            final,
        );
        const saved = parsePosition(kind, result.progress);
        if (kind === "video" && saved)
            dispatchVideoPosition(
                storagePort.dispatchEvent,
                fileId,
                "server",
                saved,
            );
        if (!writer.closed && !disposed) onProblem("");
    };

    const schedule = (writer: ServerWriterState<K>) => {
        if (
            disposed ||
            writer.closed ||
            stopped ||
            !writer.session ||
            !writer.latest ||
            writer.writing ||
            writer.timer ||
            !writer.dirty
        )
            return;
        const remaining = writer.nextSaveAt - storagePort.monotonicNowMs();
        if (remaining > 0) {
            writer.timer = setTimeout(() => {
                writer.timer = undefined;
                schedule(writer);
            }, remaining);
            return;
        }
        writer.dirty = false;
        writer.writing = put(writer, false)
            .catch((cause) => reportProblem(cause, writer.closed))
            .finally(() => {
                writer.writing = null;
                if (writer.session)
                    writer.nextSaveAt = Math.max(
                        writer.nextSaveAt,
                        storagePort.monotonicNowMs() +
                            writer.session.save_interval_seconds * 1000,
                    );
                schedule(writer);
            });
    };

    const refreshGeneration = () => {
        if (
            disposed ||
            stopped ||
            activeWriter?.beginning ||
            activeWriter?.session
        )
            return;
        generationRead?.abort();
        const controller = new AbortController();
        generationRead = controller;
        void transport
            .readGeneration(fileId, kind, controller.signal)
            .then((result) => {
                if (disposed || stopped || controller.signal.aborted) return;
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

    const detachForeground = storagePort.onForeground(refreshGeneration);
    if (generation === undefined) refreshGeneration();

    const begin = (writer: ServerWriterState<K>) => {
        if (!writer.activation || writer.beginning || writer.closed || stopped)
            return;
        const expected = writer.activation.generation;
        writer.activation = null;
        writer.attempted = true;
        if (expected === undefined) {
            reportProblem(generationProblem, writer.closed);
            return;
        }
        generationRead?.abort();
        writer.beginning = transport
            .beginSession(fileId, kind, expected)
            .then((result) => {
                if (
                    !validGeneration(result.generation) ||
                    !validSessionId(result.session_id) ||
                    !Number.isFinite(result.save_interval_seconds) ||
                    result.save_interval_seconds <= 0
                )
                    throw new Error(
                        `The ${subject} progress session could not be verified.`,
                    );
                parsePosition(kind, result.progress);
                writer.session = result;
                generation = result.generation;
                schedule(writer);
            })
            .catch((cause) => reportProblem(cause, writer.closed));
    };

    const finishWriter = (snapshot?: ReaderSnapshot<K>) => {
        const writer = activeWriter;
        if (!writer) return;
        activeWriter = null;
        const valid = validateSnapshot(kind, snapshot);
        if (valid) {
            writer.latest = valid;
            writer.latestKey = JSON.stringify(valid);
        }
        clearTimeout(writer.timer);
        writer.timer = undefined;
        writer.closed = true;
        if (stopped || !writer.latest || !writer.beginning) return;
        const key = closingSaveKey(fileId, kind);
        const finish = (async () => {
            await writer.beginning;
            await writer.writing;
            await put(writer, true);
        })()
            .catch((cause) => reportProblem(cause, true))
            .finally(() => {
                if (closingSaves.get(key) === finish) closingSaves.delete(key);
            });
        closingSaves.set(key, finish);
    };

    return {
        get closed() {
            return disposed;
        },
        get generation() {
            return generation;
        },
        async load(signal: AbortSignal): Promise<ReaderPosition<K> | null> {
            await waitForProgressSave(fileId, kind, signal);
            const result = await transport.read(fileId, kind, signal);
            return parsePosition(kind, result.progress);
        },
        observeActivation(explicit = false) {
            if (disposed || stopped) return;
            const writer = ensureWriter();
            if (writer.beginning || writer.session) return;
            if (explicit || (!writer.activation && !writer.attempted))
                writer.activation = { generation };
        },
        async start() {
            if (disposed || stopped) return;
            begin(ensureWriter());
        },
        async save(snapshot: ReaderSnapshot<K>) {
            const valid = validateSnapshot(kind, snapshot);
            if (disposed || !valid || stopped) return;
            const writer = ensureWriter();
            const key = JSON.stringify(valid);
            if (key === writer.latestKey) return;
            writer.latest = valid;
            writer.latestKey = key;
            writer.dirty = true;
            schedule(writer);
        },
        pagehide(_persisted: boolean, snapshot?: ReaderSnapshot<K>) {
            if (!disposed) finishWriter(snapshot);
        },
        close(snapshot?: ReaderSnapshot<K>) {
            if (disposed) return;
            disposed = true;
            generationRead?.abort();
            detachForeground();
            finishWriter(snapshot);
        },
    };
}

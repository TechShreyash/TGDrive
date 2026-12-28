import { createLocalProgressBackend } from "./localProgressBackend";
import {
    defaultBrowserStoragePort,
    defaultProgressTransport,
    type ProgressStrategy,
    type ReaderKind,
    type ReaderProgress,
    type ReaderProgressOptions,
} from "./progressSchema";
import { createServerProgressBackend } from "./serverProgressBackend";

export type {
    BrowserStoragePort,
    LocalProgressScope,
    OwnershipRecords,
    PdfPosition,
    ProgressSessionResponse,
    ProgressTransport,
    ReaderKind,
    ReaderPosition,
    ReaderProgress,
    ReaderProgressMode,
    ReaderProgressOptions,
    ReaderSnapshot,
    VideoPosition,
} from "./progressSchema";

function createNoopBackend<K extends ReaderKind>(): ProgressStrategy<K> {
    let closed = false;
    return {
        get closed() {
            return closed;
        },
        get generation() {
            return undefined;
        },
        async load() {
            return null;
        },
        observeActivation() {},
        async start() {},
        async save() {},
        pagehide() {},
        close() {
            closed = true;
        },
    };
}

export function createReaderProgress<K extends ReaderKind>(
    options: ReaderProgressOptions<K>,
): ReaderProgress<K> {
    const {
        fileId,
        kind,
        media,
        mode,
        onProblem,
        observedGeneration,
        transport = defaultProgressTransport,
        storage = defaultBrowserStoragePort(),
    } = options;

    const strategy: ProgressStrategy<K> =
        mode === "server"
            ? createServerProgressBackend({
                  fileId,
                  kind,
                  media,
                  onProblem,
                  observedGeneration,
                  transport,
                  storagePort: storage,
              })
            : mode === "share" || mode === "demo"
              ? createLocalProgressBackend({
                    fileId,
                    kind,
                    media,
                    scope: mode,
                    onProblem,
                    storagePort: storage,
                })
              : createNoopBackend();

    return {
        kind,
        get closed() {
            return strategy.closed;
        },
        get generation() {
            return strategy.generation;
        },
        load: strategy.load,
        observeActivation: strategy.observeActivation,
        start: strategy.start,
        save: strategy.save,
        pagehide: strategy.pagehide,
        close: strategy.close,
    };
}

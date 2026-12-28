import { api } from "../../shared/api";
import type { ImportLink } from "./importLinks";
import { IndexedRows, LargeRecoveryStorage } from "./largeRecoveryStorage";
import type {
    CancelledTransfer,
    FolderUploadMetadata,
    Job,
    JobChanges,
    LinkImportResult,
    UploadSnapshot,
} from "../../shared/types";

/** Every unfinished or recent transfer of this browser has its own saved row. */
export const RECOVERY_PREFIX = "tgdrive.uploads.v2:";

export type UploadCancelSnapshot = Partial<UploadSnapshot> & { state?: string };

export interface TransferApiPort {
    jobs(signal?: AbortSignal, since?: string): Promise<JobChanges>;
    job(id: string, signal?: AbortSignal): Promise<Job>;
    live(signal?: AbortSignal): Promise<unknown>;
    clearTransferHistory(
        excludeFolders?: string[],
    ): Promise<{ cleared: number }>;
    cancelJob(id: string): Promise<{ data: Job }>;
    cancelTransfers(ids: string[]): Promise<{ results: CancelledTransfer[] }>;
    retryJob(id: string, password?: string, newPassword?: string): Promise<Job>;
    reviewBotIntake(id: string): Promise<Job>;
    createUpload(
        name: string,
        parent_id: string,
        total_size: number,
        folderUpload?: FolderUploadMetadata,
        client_request_id?: string,
        replaces_upload_id?: string,
        modified_at?: string,
    ): Promise<UploadSnapshot>;
    uploadHead(
        id: string,
        signal?: AbortSignal,
    ): Promise<{ offset: number; length: number }>;
    upload(id: string): Promise<UploadSnapshot>;
    cancelUpload(id: string): Promise<UploadCancelSnapshot>;
    completeUpload(id: string): Promise<{ id: string; job: Job }>;
    remote(
        url: string,
        path: string,
        singleThreaded: boolean,
        client_request_id: string,
        filename?: string,
    ): Promise<{ id: string; data?: Job }>;
    importLinks(
        kind: "url" | "torrent",
        links: ImportLink[],
        path: string,
        singleThreaded: boolean,
    ): Promise<{ results: LinkImportResult[] }>;
    torrent(
        url: string,
        path: string,
        client_request_id: string,
    ): Promise<{ id: string; data?: Job }>;
    chooseTorrentFiles(id: string, files: number[]): Promise<Job>;
    remoteRequest(
        client_request_id: string,
    ): Promise<{ id: string; data: Job }>;
    cancelRemoteRequest(
        client_request_id: string,
    ): Promise<{ id: string; data: Job }>;
}

export interface DeviceLockPort {
    available(): boolean;
    run<T>(
        key: string,
        work: () => Promise<T>,
        signal?: AbortSignal,
    ): Promise<T>;
    /** Lets other tabs see that this one is open, until it closes or crashes. */
    holdTab?(id: string): void;
    /** Undefined when that tab is not open. `closed` ends together with it. */
    watchTab?(id: string): Promise<{ closed: Promise<void> } | undefined>;
}

export type SavedRows = [key: string, value: string | null][];

export interface RecoveryStoragePort {
    readonly length: number;
    key(index: number): string | null;
    getItem(key: string): string | null;
    setItem(key: string, value: string): void;
    removeItem(key: string): void;
    /** Finds the rows that cannot be read at once, and reports other tabs' rows. */
    load?(changed: (changes: SavedRows) => void): Promise<void>;
    /** Gets the newest saved row, right after its Web Lock was granted. */
    refresh?(key: string): Promise<void>;
    /** Ends when this tab's changes are saved, before a Web Lock is released. */
    saved?(): Promise<void>;
}

export const defaultTransferApiPort: TransferApiPort = api;

const localRecoveryStorage: RecoveryStoragePort = {
    get length() {
        return localStorage.length;
    },
    key: (index) => localStorage.key(index),
    getItem: (key) => localStorage.getItem(key),
    setItem: (key, value) => localStorage.setItem(key, value),
    removeItem: (key) => localStorage.removeItem(key),
};

export function browserRecoveryStorage(): RecoveryStoragePort {
    return globalThis.indexedDB
        ? new LargeRecoveryStorage(
              localRecoveryStorage,
              new IndexedRows(),
              RECOVERY_PREFIX,
          )
        : localRecoveryStorage;
}

const tabLock = (id: string) => "tgdrive.upload-tab:" + id;

export const defaultDeviceLockPort: DeviceLockPort = {
    available: () => Boolean(globalThis.navigator?.locks),
    run<T>(
        key: string,
        work: () => Promise<T>,
        signal?: AbortSignal,
    ): Promise<T> {
        if (!globalThis.navigator?.locks)
            return Promise.reject(
                new Error(
                    "Device uploads require a browser with Web Locks over HTTPS or localhost. Update your browser and reopen TGDrive securely.",
                ),
            );
        return navigator.locks.request(
            "tgdrive.device-upload:" + key,
            { signal },
            work,
        );
    },
    holdTab(id) {
        globalThis.navigator?.locks
            ?.request(tabLock(id), () => new Promise<void>(() => {}))
            .catch(() => {});
    },
    async watchTab(id) {
        const locks = globalThis.navigator?.locks;
        const { held } = (await locks?.query()) ?? {};
        if (!held?.some((lock) => lock.name === tabLock(id))) return;
        // The browser grants this once the other tab is gone.
        const closed = locks.request(
            tabLock(id),
            { mode: "shared" },
            async () => {},
        );
        return { closed };
    },
};

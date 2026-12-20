import { api } from "../../shared/api";
import type {
    FolderUploadMetadata,
    Job,
    UploadSnapshot,
} from "../../shared/types";

export interface TransferApiPort {
    jobs(signal?: AbortSignal): Promise<{ jobs: Job[] }>;
    clearTransferHistory(
        excludeFolders?: string[],
    ): Promise<{ cleared: number }>;
    cancelJob(id: string): Promise<{ data: Job }>;
    retryJob(id: string, password?: string, newPassword?: string): Promise<Job>;
    reviewBotIntake(id: string): Promise<Job>;
    createUpload(
        name: string,
        parent_id: string,
        total_size: number,
        folderUpload?: FolderUploadMetadata,
    ): Promise<UploadSnapshot>;
    uploadHead(
        id: string,
        signal?: AbortSignal,
    ): Promise<{ offset: number; length: number }>;
    upload(id: string): Promise<UploadSnapshot>;
    cancelUpload(id: string): Promise<unknown>;
    completeUpload(id: string): Promise<{ id: string; job: Job }>;
    remote(
        url: string,
        path: string,
        singleThreaded: boolean,
        client_request_id: string,
    ): Promise<{ id: string; data?: Job }>;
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
}

export const defaultTransferApiPort: TransferApiPort = {
    jobs: (signal) => api.jobs(signal),
    clearTransferHistory: (excludeFolders) =>
        api.clearTransferHistory(excludeFolders),
    cancelJob: (id) => api.cancelJob(id),
    retryJob: (id, password, newPassword) =>
        api.retryJob(id, password, newPassword),
    reviewBotIntake: (id) => api.reviewBotIntake(id),
    createUpload: (name, parent_id, total_size, folderUpload) =>
        api.createUpload(name, parent_id, total_size, folderUpload),
    uploadHead: (id, signal) => api.uploadHead(id, signal),
    upload: (id) => api.upload(id),
    cancelUpload: (id) => api.cancelUpload(id),
    completeUpload: (id) => api.completeUpload(id),
    remote: (url, path, singleThreaded, client_request_id) =>
        api.remote(url, path, singleThreaded, client_request_id),
    torrent: (url, path, client_request_id) =>
        api.torrent(url, path, client_request_id),
    chooseTorrentFiles: (id, files) => api.chooseTorrentFiles(id, files),
    remoteRequest: (client_request_id) => api.remoteRequest(client_request_id),
    cancelRemoteRequest: (client_request_id) =>
        api.cancelRemoteRequest(client_request_id),
};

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
};

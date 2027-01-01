import type {
    DriveItem,
    NodePage,
    NodeQuery,
    NodeType,
    FolderTreeRequest,
    FolderTreeResponse,
    Job,
    MainBotStatus,
    ManagementSettings,
    ManagementUpdate,
    PublicConfig,
    PremiumChallenge,
    PremiumVerification,
    ServerStatus,
    SearchResults,
    Share,
    UploadSnapshot,
    TransferTaskHistoryPage,
    FolderUploadMetadata,
    TransferLocation,
    CancelledTransfer,
    LinkImportResult,
    JobChanges,
} from "./types";
export class ApiError extends Error {
    constructor(
        message: string,
        public status = 0,
        public code = "",
        public retryAfter = 0,
    ) {
        super(message);
        this.name = "ApiError";
    }
}
export function notifyDemoFilesReadOnly(code: unknown) {
    if (code === "DEMO_FILES_READ_ONLY")
        window.dispatchEvent(new Event("tgdrive:demo-files-read-only"));
}
let sessionGeneration = 0;
/** Capture before sending: an old response must not expire a newer login. */
export function sessionExpiryHandler() {
    const generation = sessionGeneration;
    return (status: number) => {
        if (status !== 401 || generation !== sessionGeneration) return;
        sessionGeneration++;
        window.dispatchEvent(new Event("tgdrive:auth-required"));
    };
}
export type Fetcher = (url: string, options?: RequestInit) => Promise<Response>;

export async function request<T>(
    url: string,
    body?: unknown,
    options: RequestInit & {
        timeoutMs?: number;
        notifySessionExpiry?: boolean;
        fetcher?: Fetcher;
    } = {},
): Promise<T> {
    const expireSession = sessionExpiryHandler();
    const {
        timeoutMs = 60000,
        notifySessionExpiry = true,
        fetcher = fetch,
        ...fetchOptions
    } = options;
    const headers = new Headers(fetchOptions.headers);
    headers.set("Accept", "application/json");
    if (body !== undefined) headers.set("Content-Type", "application/json");
    let response: Response;
    let text: string;
    try {
        response = await fetcher(url, {
            credentials: "same-origin",
            ...fetchOptions,
            headers,
            method:
                fetchOptions.method ?? (body === undefined ? "GET" : "POST"),
            body: body === undefined ? fetchOptions.body : JSON.stringify(body),
            signal: fetchOptions.signal
                ? AbortSignal.any([
                      fetchOptions.signal,
                      AbortSignal.timeout(timeoutMs),
                  ])
                : AbortSignal.timeout(timeoutMs),
        });
        if (notifySessionExpiry && url !== "/api/checkPassword")
            expireSession(response.status);
        text = await response.text();
    } catch (error) {
        if (error instanceof DOMException && error.name === "AbortError")
            throw error;
        if (error instanceof DOMException && error.name === "TimeoutError")
            throw new ApiError(
                "TGDrive took too long to respond. Try again.",
                408,
                "REQUEST_TIMEOUT",
            );
        throw new ApiError(
            "Could not reach TGDrive. Check your connection and try again.",
        );
    }
    let data: Record<string, unknown> = {};
    try {
        if (text) data = JSON.parse(text);
    } catch {
        throw new ApiError(
            "The server returned an unreadable response. Try Again.",
            response.status,
        );
    }
    if (
        !response.ok ||
        (typeof data.status === "string" &&
            data.status !== "ok" &&
            data.status !== "cancelled" &&
            !("phase" in data))
    ) {
        const detail =
            typeof data.detail === "string"
                ? data.detail
                : typeof data.error === "string"
                  ? data.error
                  : typeof data.status === "string"
                    ? data.status
                    : "The request could not be completed.";
        notifyDemoFilesReadOnly(data.code);
        throw new ApiError(
            detail,
            response.status,
            // Only TGDrive's own JSON error has a code; an empty reply does not.
            typeof data.code === "string" ? data.code : text ? detail : "",
            Math.max(0, Number(response.headers.get("Retry-After")) || 0),
        );
    }
    return data as T;
}
export const MARKED_PAGE_SIZE = 100;
export type MarkedView = "starred" | "trash";
export interface MarkedQuery {
    q: string;
    sort: "name" | "size" | "date";
    order: "asc" | "desc";
    type?: NodeType;
}
export interface MarkedCounts {
    total: number;
    type_counts: Partial<Record<NodeType, number>>;
}

export interface CreatedFolder {
    status: "ok";
    id: string;
    path: string;
    name: string;
}

export interface BotUploadSettings {
    folder_path: string | null;
    resolved_path: string | null;
    folder_label: string;
    available: boolean;
    main_bot: MainBotStatus;
    encrypt: boolean;
    avoid_temporary_copies: boolean;
    /** Hidden from public demo visitors. */
    allowed_users: AllowedUser[] | null;
    allowed_users_saved: boolean;
    settings_url: string | null;
}
/** One computer or program that may use the drive through WebDAV. */
export interface AppPassword {
    id: string;
    name: string;
    read_only: boolean;
    created_at: number;
    last_used_at: number | null;
    folder_id: string | null;
    folder_label: string | null;
    folder_status: "ok" | "trashed" | "deleted";
}
export interface WebDavSettings {
    /** False in the public demo. */
    available: boolean;
    enabled: boolean;
    passwords: AppPassword[];
}
export interface AllowedUser {
    id: number;
    name: string | null;
}
function nodeParams(query: Partial<NodeQuery> & { auth?: string; q?: string }) {
    return new URLSearchParams(
        Object.entries(query).flatMap(([key, value]) =>
            value === undefined ? [] : [[key, String(value)]],
        ),
    );
}
function searchParams(
    query: string,
    offset: number,
    sort: "name" | "date" | "size",
    order?: "asc" | "desc",
) {
    return new URLSearchParams({
        q: query,
        offset: String(offset),
        limit: "100",
        sort,
        ...(order ? { order } : {}),
    });
}
export interface TransferHistoryContext {
    exclude_folders?: string[];
    offset?: number;
}
export function createTransferApiClient(fetcher: Fetcher = fetch) {
    const send = <T>(url: string, body?: unknown, options: RequestInit = {}) =>
        request<T>(url, body, { ...options, fetcher });
    return {
        jobs: (signal?: AbortSignal, since = "") =>
            send<JobChanges>(
                "/api/v1/jobs" +
                    (since ? "?since=" + encodeURIComponent(since) : ""),
                undefined,
                {
                    cache: "no-store",
                    signal,
                },
            ),
        job: (id: string, signal?: AbortSignal) =>
            send<Job>("/api/v1/jobs/" + encodeURIComponent(id), undefined, {
                signal,
            }),
        /** Fails until TGDrive answers and its drive is open. Costs it no query. */
        live: (signal?: AbortSignal) =>
            send<{ status: string }>("/healthz", undefined, {
                cache: "no-store",
                signal,
            }),
        clearTransferHistory: (excludeFolders: string[] = []) =>
            send<{ cleared: number }>(
                "/api/v1/transfers/history",
                { exclude_folders: excludeFolders },
                { method: "DELETE" },
            ),
        cancelJob: async (id: string) => ({
            data: await send<Job>(
                "/api/v1/jobs/" + encodeURIComponent(id) + "/cancel",
                {},
            ),
        }),
        /** Jobs, and uploads that have no job yet. */
        cancelTransfers: (ids: string[]) =>
            send<{ results: CancelledTransfer[] }>("/api/v1/jobs/cancel", {
                ids,
            }),
        retryJob: (id: string, password?: string, newPassword?: string) =>
            send<Job>(
                "/api/v1/jobs/" + encodeURIComponent(id) + "/retry",
                password === undefined && newPassword === undefined
                    ? {}
                    : { password, new_password: newPassword },
            ),
        reviewBotIntake: (id: string) =>
            send<Job>(
                "/api/v1/jobs/" + encodeURIComponent(id) + "/review-bot-intake",
                {},
            ),
        createUpload: (
            name: string,
            parent_id: string,
            total_size: number,
            folderUpload?: FolderUploadMetadata,
            client_request_id?: string,
            replaces_upload_id?: string,
            modified_at?: string,
        ) =>
            send<UploadSnapshot>("/api/v1/uploads", {
                name,
                parent_id,
                total_size,
                client_request_id,
                replaces_upload_id,
                modified_at,
                ...(folderUpload ? { folder_upload: folderUpload } : {}),
            }),
        uploadHead: async (
            id: string,
            signal?: AbortSignal,
        ): Promise<{ offset: number; length: number }> => {
            const expireSession = sessionExpiryHandler();
            const head = await fetcher(
                "/api/v1/uploads/" + encodeURIComponent(id),
                {
                    method: "HEAD",
                    credentials: "same-origin",
                    signal: signal
                        ? AbortSignal.any([signal, AbortSignal.timeout(60000)])
                        : AbortSignal.timeout(60000),
                },
            ).catch((error) => {
                if (
                    error instanceof DOMException &&
                    error.name === "TimeoutError"
                )
                    throw new ApiError(
                        "TGDrive did not confirm the upload position in time. Try Again.",
                        408,
                        "REQUEST_TIMEOUT",
                    );
                if (error instanceof TypeError)
                    throw new ApiError(errorMessage(error));
                throw error;
            });
            if (!head.ok) {
                expireSession(head.status);
                if (
                    head.status === 410 &&
                    head.headers.get("Upload-Error") === "UPLOAD_INTERRUPTED"
                )
                    throw new ApiError(
                        "TGDrive stopped before this transfer finished. Start a new upload.",
                        head.status,
                        "UPLOAD_INTERRUPTED",
                    );
                throw new ApiError(
                    head.status === 404 || head.status === 410
                        ? "This upload is no longer available. Start a new upload."
                        : "Could not check the upload position. Try Again.",
                    head.status,
                    "",
                    Math.max(0, Number(head.headers.get("Retry-After")) || 0),
                );
            }
            const offsetHeader = head.headers.get("Upload-Offset");
            const lengthHeader = head.headers.get("Upload-Length");
            const offset =
                offsetHeader === null || offsetHeader === ""
                    ? NaN
                    : Number(offsetHeader);
            const length =
                lengthHeader === null || lengthHeader === ""
                    ? NaN
                    : Number(lengthHeader);
            if (
                !Number.isSafeInteger(offset) ||
                offset < 0 ||
                !Number.isSafeInteger(length) ||
                length < 0
            )
                throw new ApiError(
                    "The server returned an invalid upload position.",
                    head.status,
                );
            return { offset, length };
        },
        upload: (id: string) =>
            send<UploadSnapshot>("/api/v1/uploads/" + encodeURIComponent(id)),
        cancelUpload: (id: string) =>
            send<UploadSnapshot & { state?: string }>(
                "/api/v1/uploads/" + encodeURIComponent(id) + "/cancel",
                {},
            ),
        completeUpload: (id: string) =>
            send<{ id: string; job: Job }>(
                "/api/v1/uploads/" + encodeURIComponent(id) + "/complete",
                {},
            ),
        remote: (
            url: string,
            path: string,
            singleThreaded: boolean,
            client_request_id: string,
            filename?: string,
        ) =>
            send<{ id: string; data?: Job }>("/api/v1/transfers/url", {
                url,
                path,
                singleThreaded,
                client_request_id,
                ...(filename ? { filename } : {}),
            }),
        importLinks: (
            kind: "url" | "torrent",
            links: { url: string; client_request_id: string }[],
            path: string,
            singleThreaded: boolean,
        ) =>
            send<{ results: LinkImportResult[] }>("/api/v1/transfers/links", {
                kind,
                path,
                links,
                singleThreaded,
                select_files: kind === "torrent",
            }),
        torrent: (url: string, path: string, client_request_id: string) =>
            send<{ id: string; data?: Job }>("/api/v1/transfers/torrent", {
                url,
                path,
                client_request_id,
                // Multi-file torrents pause after metadata so files can be chosen.
                select_files: true,
            }),
        chooseTorrentFiles: (id: string, files: number[]) =>
            send<Job>(
                "/api/v1/jobs/" + encodeURIComponent(id) + "/torrent-files",
                { files },
            ),
        remoteRequest: (client_request_id: string) =>
            send<{ id: string; data: Job }>(
                "/api/v1/transfers/requests/lookup",
                {
                    client_request_id,
                },
            ),
        cancelRemoteRequest: (client_request_id: string) =>
            send<{ id: string; data: Job }>("/api/v1/transfers/cancel", {
                client_request_id,
            }),
    };
}

const defaultTransferApi = createTransferApiClient((url, options) =>
    fetch(url, options),
);

interface SelectionResult {
    results?: {
        path: string;
        id?: string;
        error?: string;
        status?: string;
    }[];
}

/** The server changes at most this many items in one request. */
const MAX_SELECTED_ITEMS = 1000;

/** Send a large selection in parts. Repeating a part changes nothing again. */
async function inParts(
    paths: string[],
    send: (paths: string[]) => Promise<SelectionResult>,
) {
    const results: NonNullable<SelectionResult["results"]> = [];
    for (let start = 0; start < paths.length; start += MAX_SELECTED_ITEMS) {
        const part = await send(paths.slice(start, start + MAX_SELECTED_ITEMS));
        results.push(...(part.results ?? []));
    }
    return { results };
}

export const api = {
    botUploadSettings: (signal?: AbortSignal) =>
        request<BotUploadSettings>("/api/v1/settings/bot-mode", undefined, {
            signal,
        }),
    saveBotUploadSettings: (
        change: Partial<
            Pick<
                BotUploadSettings,
                "folder_path" | "encrypt" | "avoid_temporary_copies"
            >
        >,
    ) =>
        request<BotUploadSettings>(
            "/api/v1/settings/bot-mode",
            { ...change, site_url: window.location.origin },
            { method: "PATCH" },
        ),
    saveAllowedUser: ({ id, name }: AllowedUser) =>
        request<BotUploadSettings>(
            `/api/v1/settings/bot-mode/allowed-users/${id}`,
            { name },
            { method: "PUT" },
        ),
    /** Unlike saving, this never adds someone who was removed elsewhere. */
    renameAllowedUser: ({ id, name }: AllowedUser) =>
        request<BotUploadSettings>(
            `/api/v1/settings/bot-mode/allowed-users/${id}`,
            { name },
            { method: "PATCH" },
        ),
    removeAllowedUser: (id: number) =>
        request<BotUploadSettings>(
            `/api/v1/settings/bot-mode/allowed-users/${id}`,
            undefined,
            { method: "DELETE" },
        ),
    webDavSettings: (signal?: AbortSignal) =>
        request<WebDavSettings>("/api/v1/settings/webdav", undefined, {
            signal,
        }),
    saveWebDavSettings: (enabled: boolean) =>
        request<WebDavSettings>(
            "/api/v1/settings/webdav",
            { enabled },
            { method: "PATCH" },
        ),
    /** The only answer that ever contains the password. */
    createAppPassword: (
        name: string,
        readOnly: boolean,
        folderId?: string | null,
    ) =>
        request<WebDavSettings & { password: string }>(
            "/api/v1/settings/webdav/passwords",
            {
                name,
                read_only: readOnly,
                ...(folderId ? { folder_id: folderId } : {}),
            },
        ),
    revokeAppPassword: (id: string) =>
        request<WebDavSettings>(
            `/api/v1/settings/webdav/passwords/${encodeURIComponent(id)}`,
            undefined,
            { method: "DELETE" },
        ),
    markedPage: (
        view: MarkedView,
        query: MarkedQuery & { cursor?: string; limit?: number },
        signal?: AbortSignal,
    ) =>
        request<Pick<NodePage, "items" | "next_cursor"> & { revision: number }>(
            `/api/v1/${view}?${nodeParams({ ...query, limit: query.limit ?? MARKED_PAGE_SIZE })}`,
            undefined,
            { signal },
        ),
    markedCounts: (
        view: MarkedView,
        {
            q,
            type,
            revision,
        }: Pick<MarkedQuery, "q" | "type"> & { revision: number },
        signal?: AbortSignal,
    ) => {
        const params = new URLSearchParams({ q, counts: "true" });
        if (type) params.set("type", type);
        if (revision !== undefined) params.set("revision", String(revision));
        return request<MarkedCounts>(`/api/v1/${view}?${params}`, undefined, {
            signal,
        });
    },
    star: (path: string, starred: boolean) =>
        request("/api/v1/starred", { path, starred }, { method: "PATCH" }),

    transferLocation: (
        transfer_id: string | undefined,
        destination: string,
        completed: boolean,
    ) =>
        request<TransferLocation>("/api/v1/transfers/location", {
            transfer_id,
            destination,
            completed,
        }),
    config: () =>
        request<PublicConfig>("/api/config", undefined, { cache: "no-store" }),
    session: (signal?: AbortSignal) =>
        request<{
            authenticated: boolean;
            demo_read_only?: boolean;
            demo_admin?: boolean;
            demo_open?: boolean;
        }>("/api/v1/session", undefined, { cache: "no-store", signal }),
    /** Start or extend a visit to an open demo; `renew_after` is in seconds. */
    startDemoVisit: async (signal?: AbortSignal) => {
        const result = await request<{ renew_after: number }>(
            "/api/demo/session",
            {},
            { signal, notifySessionExpiry: false },
        );
        sessionGeneration++;
        return result;
    },
    login: async (password: string) => {
        for (let attempt = 1; ; attempt++) {
            try {
                const result = await request("/api/checkPassword", {
                    pass: password,
                });
                sessionGeneration++;
                return result;
            } catch (error) {
                if (
                    !(error instanceof ApiError) ||
                    error.status !== 429 ||
                    error.code !== "LOGIN_BUSY" ||
                    attempt >= 3
                )
                    throw error;
                const delay = Math.min(2, Math.max(1, error.retryAfter));
                await new Promise<void>((resolve) =>
                    setTimeout(resolve, delay * 1000),
                );
            }
        }
    },
    logout: async () => {
        const result = await request("/api/logout", {});
        sessionGeneration++;
        return result;
    },
    /** `quiet` requests run ahead of need, so a refusal must not sign out. */
    nodes: (query: NodeQuery, signal?: AbortSignal, quiet = false) =>
        request<NodePage>("/api/v1/nodes?" + nodeParams(query), undefined, {
            signal,
            notifySessionExpiry: !quiet,
        }),
    recent: (
        query: { type?: NodeType; cursor?: string; limit: 25 | 50 | 100 },
        signal?: AbortSignal,
        quiet = false,
    ) =>
        request<Pick<NodePage, "items" | "next_cursor">>(
            "/api/v1/recent?" + nodeParams(query),
            undefined,
            { signal, notifySessionExpiry: !quiet },
        ),
    sharedNodes: (query: NodeQuery, auth: string, signal?: AbortSignal) => {
        if (!auth)
            return Promise.reject(
                new ApiError("This share link is incomplete.", 404),
            );
        return request<NodePage>(
            "/api/v1/shared/nodes?" +
                nodeParams({
                    ...query,
                    parent_id:
                        query.parent_id === "/root" ? "/" : query.parent_id,
                    auth,
                }),
            undefined,
            { signal, notifySessionExpiry: false },
        );
    },
    /** Every subfolder of a folder; folder lists are small, so follow the cursor. */
    folders: async (parent_id: string, signal?: AbortSignal) => {
        const folders: DriveItem[] = [];
        let cursor: string | undefined;
        do {
            const page = await api.nodes(
                { parent_id, limit: 500, type: "folder", cursor },
                signal,
            );
            folders.push(...page.items);
            cursor = page.next_cursor ?? undefined;
        } while (cursor);
        return folders;
    },
    search: (
        query: string,
        offset = 0,
        sort: "name" | "date" | "size" = "name",
        signal?: AbortSignal,
        order?: "asc" | "desc",
    ) => {
        const params = searchParams(query, offset, sort, order);
        return request<SearchResults>("/api/v1/search?" + params, undefined, {
            signal,
        });
    },
    sharedSearch: (
        query: string,
        offset: number,
        sort: "name" | "date" | "size",
        auth: string,
        signal?: AbortSignal,
        order?: "asc" | "desc",
    ) => {
        const params = searchParams(query, offset, sort, order);
        params.set("auth", auth);
        return request<SearchResults>(
            "/api/v1/shared/search?" + params,
            undefined,
            { signal, notifySessionExpiry: false },
        );
    },
    folder: (path: string, name: string) =>
        request<CreatedFolder>("/api/v1/folders", { path, name }),
    prepareFolderTree: (payload: FolderTreeRequest, signal?: AbortSignal) =>
        request<FolderTreeResponse>("/api/v1/folders/tree", payload, {
            signal,
        }),
    rename: (path: string, name: string) =>
        request("/api/v1/nodes/rename", { path, name }),
    bulk: (
        paths: string[],
        action: "trash" | "restore" | "delete",
        allow_public_exposure = false,
    ) =>
        inParts(paths, (part) =>
            request("/api/v1/nodes/bulk", {
                paths: part,
                action,
                allow_public_exposure,
            }),
        ),
    /** How many active links moving these items to Trash would revoke. */
    activeLinks: async (paths: string[]) => {
        let active_links = 0;
        await inParts(paths, async (part) => {
            const found = await request<{ active_links: number }>(
                "/api/v1/nodes/active-links",
                { paths: part },
            );
            active_links += found.active_links;
            return {};
        });
        return { active_links };
    },
    move: (
        paths: string[],
        destination: string,
        conflict: string,
        allow_public_exposure = false,
    ) =>
        inParts(paths, (part) =>
            request("/api/v1/nodes/move", {
                paths: part,
                destination,
                conflict,
                allow_public_exposure,
            }),
        ),
    /** Copies are there at once, unless there are too many for one request. */
    copy: async (
        paths: string[],
        destination: string,
        allow_public_exposure = false,
    ) => {
        let continues = false;
        await inParts(paths, async (part) => {
            const { job } = await request<{ job: Job | null }>(
                "/api/v1/nodes/copy",
                { paths: part, destination, allow_public_exposure },
            );
            continues ||= job !== null;
            return {};
        });
        return { continues };
    },
    shares: async (signal?: AbortSignal) => {
        const shares: Share[] = [];
        const params = new URLSearchParams({ limit: "200" });
        let cursor: string | null | undefined;
        do {
            if (cursor) params.set("cursor", cursor);
            const page = await request<{
                shares: Share[];
                next_cursor?: string | null;
            }>(`/api/v1/shares?${params}`, undefined, { signal });
            shares.push(...page.shares);
            cursor = page.next_cursor;
        } while (cursor);
        return { shares };
    },
    /** The active Download Link of a file that lasts longest. */
    downloadLink: (path: string, signal?: AbortSignal) =>
        request<{ link: Share | null; password_link: boolean }>(
            "/api/v1/download-links?" + new URLSearchParams({ path }),
            undefined,
            { signal },
        ),
    createDownloadLink: (
        path: string,
        expires_in_days: number | null,
        expires_at?: string,
    ) =>
        request<{ id: string; url: string; expires_at: string | null }>(
            "/api/v1/download-links",
            { path, expires_in_days, expires_at, new: true },
        ),
    shareLink: (path: string, share_id?: string) =>
        request<{
            auth: string;
            path: string;
            type: "file" | "folder";
            node_id: string;
        }>("/api/v1/shares/link", { path, share_id }),
    share: (
        path: string,
        expires_in_days: number | null,
        label = "",
        expires_at?: string,
        password?: string,
    ) =>
        request<{ auth: string; path: string; expires_at: string | null }>(
            "/api/v1/shares",
            { path, expires_in_days, label, expires_at, password },
        ),
    revoke: (path: string, share_id?: string) =>
        request("/api/v1/shares", { path, share_id }, { method: "DELETE" }),
    status: (signal?: AbortSignal) =>
        request<ServerStatus>("/api/v1/status", undefined, {
            signal,
        }),
    backup: () =>
        request<{
            saved: {
                main_channel: boolean;
                backup_channel: boolean | null;
            } | null;
        }>("/api/v1/backup", {}),
    useThisDrive: (message_ids: number[]) =>
        request("/api/v1/backup/use-this-drive", { message_ids }),
    refreshConnections: (signal?: AbortSignal) =>
        request<ManagementSettings>("/api/v1/settings/refresh", {}, { signal }),
    settings: (signal?: AbortSignal) =>
        request<ManagementSettings>("/api/v1/settings", undefined, {
            signal,
        }),
    saveSettings: (value: ManagementUpdate) =>
        request<ManagementSettings>("/api/v1/settings", value, {
            method: "PATCH",
            timeoutMs: 120000,
        }),
    startPremiumLogin: (
        expected_revision: number,
        phone: string,
        label: string,
    ) =>
        request<PremiumChallenge>("/api/v1/settings/premium-login/start", {
            expected_revision,
            phone,
            label,
        }),
    verifyPremiumLogin: (
        challenge_id: string,
        value: { code?: string; password?: string },
    ) =>
        request<PremiumVerification>(
            "/api/v1/settings/premium-login/verify",
            {
                challenge_id,
                ...value,
            },
            { timeoutMs: 120000 },
        ),
    cancelPremiumLogin: (challenge_id: string) =>
        request(
            "/api/v1/settings/premium-login/" +
                encodeURIComponent(challenge_id),
            undefined,
            { method: "DELETE" },
        ),
    ...defaultTransferApi,
    transferTaskHistory: (
        status: string,
        page: number,
        signal?: AbortSignal,
        search = "",
        context: TransferHistoryContext = {},
    ) => {
        return request<TransferTaskHistoryPage>(
            "/api/v1/transfers/history/tasks",
            { status, page, limit: 20, q: search, ...context },
            {
                signal,
            },
        );
    },
};
export function errorMessage(error: unknown): string {
    return error instanceof Error
        ? error.message
        : "Something went wrong. Please try again.";
}

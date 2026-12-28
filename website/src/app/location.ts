import {
    KNOWN_FILE_FILTERS,
    type FileFilter,
} from "../features/files/fileFilters";
import {
    SORT_OPTIONS,
    type FileSort,
    type SortOrder,
} from "../features/files/fileSorting";
import { isSharedPage, itemLink, type View } from "../shared/types";

export type SettingsSection =
    "cache" | "transfers" | "bot-imports" | "webdav" | "regional";

export interface ListingPosition {
    page: number;
    focus: string;
    sort?: FileSort;
    order?: SortOrder;
    filter?: FileFilter;
    query: string;
}

export interface AppLocation {
    path: string;
    auth: string;
    view: View;
    settingsSection: SettingsSection;
    previewId: string;
    previewFromListing: boolean;
    position: ListingPosition;
    returningToListing: boolean;
    highlightId: string;
    /** `/?signin=1` asks for the sign-in form of an open demo. */
    signIn: boolean;
}

export interface LocationHost {
    readonly href: string;
    readonly state: unknown;
    pushState(state: Record<string, unknown>, url: string): void;
    replaceState(state: Record<string, unknown>, url: string): void;
    back(): void;
}

const KNOWN_VIEWS: readonly View[] = [
    "activity",
    "logs",
    "recent",
    "starred",
    "shares",
    "connections",
    "storage",
    "settings",
    "preloads",
    "performance",
];

const KNOWN_SETTINGS_SECTIONS: readonly SettingsSection[] = [
    "cache",
    "transfers",
    "bot-imports",
    "webdav",
    "regional",
];

function asRecord(value: unknown): Record<string, unknown> | null {
    return typeof value === "object" && value !== null
        ? (value as Record<string, unknown>)
        : null;
}

function browserLocationHost(): LocationHost {
    return {
        get href() {
            return window.location.href;
        },
        get state() {
            return window.history.state;
        },
        pushState(state, url) {
            window.history.pushState(state, "", url);
        },
        replaceState(state, url) {
            window.history.replaceState(state, "", url);
        },
        back() {
            window.history.back();
        },
    };
}

export function listingPosition(
    historyState: unknown = window.history.state,
): ListingPosition {
    const position = asRecord(asRecord(historyState)?.tgdriveListing);
    return {
        page:
            typeof position?.page === "number" &&
            Number.isSafeInteger(position.page) &&
            position.page >= 0
                ? position.page
                : 0,
        focus: typeof position?.focus === "string" ? position.focus : "",
        sort: SORT_OPTIONS.find(({ value }) => value === position?.sort)?.value,
        order:
            position?.order === "asc" || position?.order === "desc"
                ? position.order
                : undefined,
        filter: KNOWN_FILE_FILTERS.find((value) => value === position?.filter),
        query: typeof position?.query === "string" ? position.query : "",
    };
}

export function rememberListing(
    update: Partial<ListingPosition>,
    host: LocationHost = browserLocationHost(),
): void {
    const current = listingPosition(host.state);
    if (
        Object.entries(update).every(
            ([key, value]) => current[key as keyof ListingPosition] === value,
        )
    )
        return;
    const next = { ...current, ...update };
    if (next.page !== current.page && update.focus === undefined)
        next.focus = "";
    host.replaceState(
        { ...asRecord(host.state), tgdriveListing: next },
        host.href,
    );
}

export function searchHistoryOffset(
    historyState: unknown = window.history.state,
): number {
    const value = asRecord(historyState)?.tgdriveSearchOffset;
    return typeof value === "number" &&
        Number.isSafeInteger(value) &&
        value >= 0 &&
        value % 100 === 0
        ? value
        : 0;
}

export function searchHistoryOrigin(
    historyState: unknown = window.history.state,
): string | null {
    const value = asRecord(historyState)?.tgdriveSearchOrigin;
    return typeof value === "string" ? value : null;
}

export function writeSearchOffset(
    offset: number,
    host: LocationHost = browserLocationHost(),
): void {
    host.replaceState(
        { ...asRecord(host.state), tgdriveSearchOffset: offset },
        host.href,
    );
}

export function readLocation(
    host: LocationHost = browserLocationHost(),
): AppLocation {
    const url = new URL(host.href);
    const path = url.searchParams.get("path") || "/";
    const requested = url.searchParams.get("view");
    const auth = url.searchParams.get("auth") || "";
    // Older bot messages link to these settings under Transfer limits.
    const section =
        url.hash === "#bot-mode"
            ? "bot-imports"
            : url.searchParams.get("section");
    const view: View = isSharedPage(path, auth)
        ? "files"
        : path === "/trash"
          ? "trash"
          : (KNOWN_VIEWS.find((entry) => entry === requested) ?? "files");
    const settingsSection: SettingsSection =
        KNOWN_SETTINGS_SECTIONS.find((entry) => entry === section) ?? "cache";
    const state = asRecord(host.state);
    return {
        path,
        auth,
        view,
        settingsSection,
        previewId: url.searchParams.get("preview") || "",
        previewFromListing: state?.tgdrivePreview === true,
        position: listingPosition(state),
        returningToListing: false,
        highlightId:
            typeof state?.tgdriveHighlight === "string"
                ? state.tgdriveHighlight
                : "",
        signIn: url.searchParams.get("signin") === "1",
    };
}

export function buildAppUrl(
    path: string,
    view: View = "files",
    auth = "",
    settingsSection: SettingsSection = "cache",
): string {
    const params = new URLSearchParams();
    if (path !== "/")
        params.set("path", path.startsWith("/search_") ? path : itemLink(path));
    if (view !== "files" && view !== "trash") params.set("view", view);
    if (view === "settings") params.set("section", settingsSection);
    if (auth) params.set("auth", auth);
    return "/" + (params.size ? "?" + params.toString() : "");
}

/** Open the sign-in form of an open demo, or leave it after signing in. */
export function signInLocation(
    open: boolean,
    host: LocationHost = browserLocationHost(),
): AppLocation {
    if (open) host.pushState({}, "/?signin=1");
    else {
        const url = new URL(host.href);
        url.searchParams.delete("signin");
        host.replaceState(
            asRecord(host.state) ?? {},
            url.pathname + url.search + url.hash,
        );
    }
    return readLocation(host);
}

export function navigateLocation(
    host: LocationHost,
    path: string,
    view: View = "files",
    auth = "",
    replace = false,
    state: Record<string, unknown> = {},
    settingsSection: SettingsSection = "cache",
): AppLocation {
    const target = buildAppUrl(path, view, auth, settingsSection);
    if (replace) host.replaceState(state, target);
    else host.pushState(state, target);
    return readLocation(host);
}

export function pushPreviewLocation(
    host: LocationHost,
    itemId: string,
    itemFolderPath: string,
    isRecent: boolean,
): AppLocation {
    const url = new URL(host.href);
    if (isRecent) {
        url.search = new URLSearchParams({
            path: itemLink(itemFolderPath),
        }).toString();
    }
    url.searchParams.set("preview", itemId);
    const nextState = isRecent
        ? { tgdrivePreview: true }
        : { ...asRecord(host.state), tgdrivePreview: true };
    host.pushState(nextState, url.pathname + url.search);
    return readLocation(host);
}

/** Another file in the open viewer. Back still leads to the listing. */
export function replacePreviewLocation(
    host: LocationHost,
    itemId: string,
    /** The folder of the file, when the viewer was opened from Recent. */
    itemFolderPath?: string,
): AppLocation {
    const url = new URL(host.href);
    if (itemFolderPath !== undefined)
        url.searchParams.set("path", itemLink(itemFolderPath));
    url.searchParams.set("preview", itemId);
    host.replaceState(asRecord(host.state) ?? {}, url.pathname + url.search);
    return readLocation(host);
}

/**
 * Closes a preview URL. Returns null when `history.back()` was triggered
 * (the `popstate` handler will refresh state), or the updated location after
 * stripping the `preview` query param directly.
 */
export function clearPreviewLocation(
    host: LocationHost = browserLocationHost(),
): AppLocation | null {
    if (asRecord(host.state)?.tgdrivePreview) {
        host.back();
        return null;
    }
    const url = new URL(host.href);
    url.searchParams.delete("preview");
    host.replaceState({}, url.pathname + url.search);
    return readLocation(host);
}

export function browserLocation(): AppLocation {
    return readLocation(browserLocationHost());
}

export const defaultLocationHost = browserLocationHost();

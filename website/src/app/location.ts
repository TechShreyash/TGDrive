import { SORT_OPTIONS, type FileSort } from "../features/files/SortMenu";
import type { FileFilter } from "../features/files/FileBrowser";
import type { SortOrder } from "../features/files/fileSorting";
import { itemLink, type View } from "../shared/types";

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
    settingsSection: string;
    previewId: string;
    previewFromListing: boolean;
    position: ListingPosition;
    returningToListing: boolean;
    highlightId: string;
}

export interface LocationHost {
    readonly href: string;
    readonly state: Record<string, unknown> | null | undefined;
    pushState(state: Record<string, unknown>, url: string): void;
    replaceState(state: Record<string, unknown>, url: string): void;
    back(): void;
}

const KNOWN_VIEWS: ReadonlySet<string> = new Set([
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
]);

const KNOWN_SETTINGS_SECTIONS: ReadonlySet<string> = new Set([
    "cache",
    "transfers",
    "regional",
]);

const KNOWN_FILTERS: readonly FileFilter[] = [
    "all",
    "folder",
    "media",
    "docs",
    "audio",
    "other",
];

function browserLocationHost(): LocationHost {
    return {
        get href() {
            return window.location.href;
        },
        get state() {
            return window.history.state as Record<string, unknown> | null;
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

export function createMemoryLocationHost(
    initialHref: string,
    initialState: Record<string, unknown> = {},
): LocationHost {
    let href = initialHref;
    let state: Record<string, unknown> = initialState;
    return {
        get href() {
            return href;
        },
        get state() {
            return state;
        },
        pushState(nextState, url) {
            href = new URL(url, href).href;
            state = nextState;
        },
        replaceState(nextState, url) {
            href = new URL(url, href).href;
            state = nextState;
        },
        back() {
            /* Stubbed by tests when verifying back navigation. */
        },
    };
}

export function listingPosition(
    historyState: Record<string, unknown> | null | undefined = window.history
        .state,
): ListingPosition {
    const position = historyState?.tgdriveListing as
        Partial<Record<keyof ListingPosition, unknown>> | undefined;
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
        filter: KNOWN_FILTERS.find((value) => value === position?.filter),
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
    host.replaceState({ ...host.state, tgdriveListing: next }, host.href);
}

export function searchHistoryOffset(
    historyState: Record<string, unknown> | null | undefined = window.history
        .state,
): number {
    const value = historyState?.tgdriveSearchOffset;
    return typeof value === "number" &&
        Number.isSafeInteger(value) &&
        value >= 0 &&
        value % 100 === 0
        ? value
        : 0;
}

export function searchHistoryOrigin(
    historyState: Record<string, unknown> | null | undefined = window.history
        .state,
): string | null {
    const value = historyState?.tgdriveSearchOrigin;
    return typeof value === "string" ? value : null;
}

export function writeSearchOffset(
    offset: number,
    host: LocationHost = browserLocationHost(),
): void {
    host.replaceState(
        { ...host.state, tgdriveSearchOffset: offset },
        host.href,
    );
}

export function readLocation(
    host: LocationHost = browserLocationHost(),
): AppLocation {
    const url = new URL(host.href);
    const path = url.searchParams.get("path") || "/";
    const requested = url.searchParams.get("view");
    const section = url.searchParams.get("section");
    const view: View = path.startsWith("/share_")
        ? "files"
        : path === "/trash"
          ? "trash"
          : requested && KNOWN_VIEWS.has(requested)
            ? (requested as View)
            : "files";
    const state = host.state;
    return {
        path,
        auth: url.searchParams.get("auth") || "",
        view,
        settingsSection:
            section && KNOWN_SETTINGS_SECTIONS.has(section) ? section : "cache",
        previewId: url.searchParams.get("preview") || "",
        previewFromListing: state?.tgdrivePreview === true,
        position: listingPosition(state),
        returningToListing: false,
        highlightId:
            typeof state?.tgdriveHighlight === "string"
                ? state.tgdriveHighlight
                : "",
    };
}

export function buildAppUrl(
    path: string,
    view: View = "files",
    auth = "",
    settingsSection = "cache",
): string {
    const params = new URLSearchParams();
    if (path !== "/")
        params.set("path", path.startsWith("/search_") ? path : itemLink(path));
    if (view !== "files" && view !== "trash") params.set("view", view);
    if (view === "settings") params.set("section", settingsSection);
    if (auth) params.set("auth", auth);
    return "/" + (params.size ? "?" + params.toString() : "");
}

export function navigateLocation(
    host: LocationHost,
    path: string,
    view: View = "files",
    auth = "",
    replace = false,
    state: Record<string, unknown> = {},
    settingsSection = "cache",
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
        : { ...host.state, tgdrivePreview: true };
    host.pushState(nextState, url.pathname + url.search);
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
    if (host.state?.tgdrivePreview) {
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

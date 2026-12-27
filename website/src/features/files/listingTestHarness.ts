import { vi } from "vitest";
import type { MarkedCounts } from "../../shared/api";
import type {
    DriveItem,
    NodePage,
    NodeQuery,
    SearchResults,
} from "../../shared/types";
import type { DriveListingQuery, DriveListingTransport } from "./driveListing";

export function makeItem(
    id: string,
    name = id,
    type: "file" | "folder" = "file",
): DriveItem {
    return {
        id,
        name,
        path: "/",
        type,
        size: type === "file" ? 10 : undefined,
    };
}

export function deferred<T>() {
    let resolve!: (value: T) => void;
    let reject!: (reason?: unknown) => void;
    const promise = new Promise<T>((res, rej) => {
        resolve = res;
        reject = rej;
    });
    return { promise, resolve, reject };
}

export function baseQuery(
    overrides: Partial<DriveListingQuery> = {},
): DriveListingQuery {
    return {
        view: "files",
        path: "/",
        auth: "",
        authenticated: true,
        recoveryOnly: false,
        publicShareLocked: false,
        folderSort: "name",
        folderOrder: "asc",
        markedSort: "name",
        markedOrder: "asc",
        searchSort: "name",
        searchOrder: "asc",
        searchOffset: 0,
        scopedQuery: "",
        folderFilter: "all",
        savedPage: 0,
        positionKey: { page: 0 },
        highlightId: "",
        historicalItem: "",
        ...overrides,
    };
}

export function fakeTransport(
    overrides: Partial<DriveListingTransport> = {},
): DriveListingTransport {
    return {
        nodes: vi.fn(async (): Promise<NodePage> => ({
            items: [],
            total: 0,
            offset: 0,
            next_cursor: null,
            folder: {
                ...makeItem("root", "My Files", "folder"),
                breadcrumbs: [],
            },
        })),
        recent: vi.fn(async () => ({ items: [], next_cursor: null })),
        sharedNodes: vi.fn(async (): Promise<NodePage> => ({
            items: [],
            total: 0,
            offset: 0,
            next_cursor: null,
        })),
        search: vi.fn(async (): Promise<SearchResults> => ({
            query: "",
            items: [],
            total: 0,
            has_more: false,
            next_offset: null,
        })),
        sharedSearch: vi.fn(async (): Promise<SearchResults> => ({
            query: "",
            items: [],
            total: 0,
            has_more: false,
            next_offset: null,
        })),
        markedPage: vi.fn(async () => ({
            items: [],
            next_cursor: null,
            revision: 1,
        })),
        markedCounts: vi.fn(async (): Promise<MarkedCounts> => ({
            total: 0,
            type_counts: {},
        })),
        ...overrides,
    };
}

/** A folder of `total` files that honors limit, offset, cursor and around. */
export function folderServer(total: number, prefix = "f-") {
    const items = Array.from({ length: total }, (_, index) =>
        makeItem(prefix + index),
    );
    return vi.fn(async (query: NodeQuery): Promise<NodePage> => {
        const index = query.around
            ? items.findIndex((row) => row.id === query.around)
            : undefined;
        const start =
            index ??
            (query.cursor ? Number(query.cursor) : (query.offset ?? 0));
        const end = Math.min(items.length, start + query.limit);
        return {
            items: items.slice(start, end),
            total: items.length,
            offset: query.offset ?? 0,
            next_cursor: end < items.length ? String(end) : null,
            index,
        };
    });
}

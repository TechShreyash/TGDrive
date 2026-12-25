import { describe, expect, it, vi } from "vitest";
import {
    ApiError,
    type MarkedCounts,
    type MarkedQuery,
    type MarkedView,
} from "../../shared/api";
import type {
    DriveItem,
    NodePage,
    NodeQuery,
    SearchResults,
} from "../../shared/types";
import {
    computeListingKeys,
    createDriveListing,
    deriveDisplayDirectory,
    type DriveListingQuery,
    type DriveListingTransport,
} from "./driveListing";

function makeItem(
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

function deferred<T>() {
    let resolve!: (value: T) => void;
    let reject!: (reason?: unknown) => void;
    const promise = new Promise<T>((res, rej) => {
        resolve = res;
        reject = rej;
    });
    return { promise, resolve, reject };
}

function baseQuery(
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

function fakeTransport(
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

describe("DriveListing controller", () => {
    it("loads folder pages, fetches sparse pages on demand, and looks up around/preview items", async () => {
        const items = Array.from({ length: 250 }, (_, index) =>
            makeItem(`f-${index}`, `file-${index}.txt`),
        );
        const nodes = vi.fn(async (query: NodeQuery): Promise<NodePage> => {
            if (query.around) {
                const idx = items.findIndex((row) => row.id === query.around);
                const found = idx >= 0 ? items[idx] : undefined;
                return {
                    items: found ? [found] : [],
                    index: found ? idx : undefined,
                    total: items.length,
                    offset: 0,
                    next_cursor: null,
                };
            }
            const start = query.cursor
                ? Number(query.cursor)
                : (query.offset ?? 0);
            const end = Math.min(items.length, start + query.limit);
            return {
                items: items.slice(start, end),
                total: items.length,
                offset: query.offset ?? 0,
                next_cursor: end < items.length ? String(end) : null,
                folder: {
                    ...makeItem("root", "My Files", "folder"),
                    breadcrumbs: [],
                },
            };
        });
        const listing = createDriveListing(fakeTransport({ nodes }));
        listing.syncQuery(baseQuery());
        await vi.waitFor(() =>
            expect(listing.getSnapshot().loading).toBe(false),
        );
        const snap = listing.getSnapshot();
        const dir = deriveDisplayDirectory(
            snap,
            computeListingKeys(baseQuery()),
            false,
        );
        expect(snap.pages.total).toBe(250);
        expect(snap.pages.loaded).toBe(200);
        expect(snap.pages.cursor).toBe("200");
        expect(dir.contents["f-0"]?.name).toBe("file-0.txt");

        await listing.ensurePage(2);
        expect(listing.getSnapshot().pages.rows[249]?.id).toBe("f-249");
        expect(listing.getSnapshot().pages.loaded).toBe(250);

        expect(await listing.fetchAround("f-210")).toBe(210);
        expect((await listing.lookupItem("f-215"))?.id).toBe("f-215");
        listing.dispose();
    });

    it("loads search results and resets offset when a later page is empty", async () => {
        const onSearchOffsetReset = vi.fn();
        const search = vi
            .fn<DriveListingTransport["search"]>()
            .mockResolvedValueOnce({
                query: "report",
                items: [],
                total: 0,
                has_more: false,
                capped: true,
                next_offset: null,
            });
        const listing = createDriveListing(fakeTransport({ search }), {
            onSearchOffsetReset,
        });
        listing.syncQuery(
            baseQuery({
                path: "/search_report",
                searchOffset: 100,
                searchSort: "size",
                searchOrder: "desc",
            }),
        );
        await vi.waitFor(() =>
            expect(listing.getSnapshot().loading).toBe(false),
        );
        expect(search).toHaveBeenCalledWith(
            "report",
            100,
            "size",
            expect.any(AbortSignal),
            "desc",
        );
        expect(listing.getSnapshot().search.capped).toBe(true);
        expect(onSearchOffsetReset).toHaveBeenCalledOnce();
        listing.dispose();
    });

    it("searches a shared folder with the link's credential and never the whole drive", async () => {
        const sharedSearch = vi.fn(async (): Promise<SearchResults> => ({
            query: "photo",
            items: [makeItem("s-1", "photo.jpg")],
            total: 1,
            capped: true,
            has_more: false,
            next_offset: null,
            share_home: "/above/shared",
        }));
        const transport = fakeTransport({ sharedSearch });
        const listing = createDriveListing(transport);
        listing.syncQuery(
            baseQuery({
                path: "/search_photo",
                auth: "share-token",
                authenticated: null,
            }),
        );
        await vi.waitFor(() =>
            expect(listing.getSnapshot().search.items).toHaveLength(1),
        );
        expect(sharedSearch).toHaveBeenCalledWith(
            "photo",
            0,
            "name",
            "share-token",
            expect.any(AbortSignal),
            "asc",
        );
        expect(transport.search).not.toHaveBeenCalled();
        expect(listing.getSnapshot().search.capped).toBe(true);
        expect(listing.getSnapshot().plainDirectory.share_home).toBe(
            "/above/shared",
        );
        listing.dispose();
    });

    it("waits for a free place when visitor searches are busy", async () => {
        vi.useFakeTimers();
        try {
            const sharedSearch = vi
                .fn<DriveListingTransport["sharedSearch"]>()
                .mockRejectedValueOnce(new ApiError("Search is busy.", 429))
                .mockResolvedValue({
                    query: "photo",
                    items: [makeItem("s-1", "photo.jpg")],
                    has_more: false,
                    next_offset: null,
                });
            const listing = createDriveListing(fakeTransport({ sharedSearch }));
            listing.syncQuery(
                baseQuery({ path: "/search_photo", auth: "share-token" }),
            );
            await vi.advanceTimersByTimeAsync(0);
            expect(listing.getSnapshot().loading).toBe(true);
            expect(listing.getSnapshot().loadFailure).toBeNull();
            await vi.advanceTimersByTimeAsync(1000);
            expect(listing.getSnapshot().search.items).toHaveLength(1);

            // It gives up after a few tries, and stops when the visitor moves on.
            sharedSearch.mockReset();
            sharedSearch.mockRejectedValue(
                new ApiError("Search is busy.", 429),
            );
            listing.syncQuery(
                baseQuery({ path: "/search_video", auth: "share-token" }),
            );
            await vi.advanceTimersByTimeAsync(10_000);
            expect(sharedSearch).toHaveBeenCalledTimes(4);
            expect(listing.getSnapshot().loadFailure?.message).toContain(
                "busy",
            );
            sharedSearch.mockClear();
            listing.syncQuery(
                baseQuery({ path: "/search_music", auth: "share-token" }),
            );
            await vi.advanceTimersByTimeAsync(0);
            listing.dispose();
            await vi.advanceTimersByTimeAsync(10_000);
            expect(sharedSearch).toHaveBeenCalledTimes(1);
        } finally {
            vi.useRealTimers();
        }
    });

    it("reports a locked or dead link from a shared search like the folder does", async () => {
        for (const [code, kind] of [
            ["SHARE_PASSWORD_REQUIRED", "password"],
            ["", "unavailable"],
        ]) {
            const onShareAuthFailure = vi.fn();
            const listing = createDriveListing(
                fakeTransport({
                    sharedSearch: vi.fn(async () => {
                        throw new ApiError("Invalid share link", 403, code);
                    }),
                }),
                { onShareAuthFailure },
            );
            listing.syncQuery(
                baseQuery({ path: "/search_photo", auth: "share-token" }),
            );
            await vi.waitFor(() =>
                expect(onShareAuthFailure).toHaveBeenCalledWith(
                    "share-token",
                    kind,
                    expect.any(String),
                ),
            );
            listing.dispose();
        }
    });

    it("pages Starred in server order, loads exact counts, and leaves visited pages intact on background refresh", async () => {
        const page1 = [makeItem("s-1"), makeItem("s-2")];
        const page2 = [makeItem("s-3")];
        const markedPage = vi.fn<DriveListingTransport["markedPage"]>(
            async (
                _view: MarkedView,
                query: MarkedQuery & { cursor?: string },
            ) =>
                query.cursor === "c2"
                    ? { items: page2, next_cursor: null, revision: 7 }
                    : { items: page1, next_cursor: "c2", revision: 7 },
        );
        const markedCounts = vi.fn<DriveListingTransport["markedCounts"]>(
            async () => ({
                total: 3,
                type_counts: { other: 3 },
            }),
        );
        const listing = createDriveListing(
            fakeTransport({ markedPage, markedCounts }),
        );
        listing.syncQuery(
            baseQuery({
                view: "starred",
                path: "/",
                markedSort: "modified",
                markedOrder: "desc",
                scopedQuery: "foo",
            }),
        );
        await vi.waitFor(() =>
            expect(listing.getSnapshot().marked.counts?.total).toBe(3),
        );
        expect(markedPage).toHaveBeenCalledWith(
            "starred",
            { q: "foo", sort: "date", order: "desc", type: undefined },
            expect.any(AbortSignal),
        );
        expect(markedCounts).toHaveBeenCalledWith(
            "starred",
            { q: "foo", type: undefined, revision: 7 },
            expect.any(AbortSignal),
        );
        await listing.nextMarkedPage();
        expect(listing.getSnapshot().marked.page).toBe(1);
        expect(listing.getSnapshot().marked.pages).toHaveLength(2);

        // Ordinary background reload keeps visited pages in place (ADR 0001).
        markedPage.mockClear();
        const bgOk = await listing.reload();
        expect(bgOk).toBe(true);
        expect(markedPage).not.toHaveBeenCalled();
        expect(listing.getSnapshot().marked.page).toBe(1);

        // Confirmed catalog change refreshes page 1 automatically without external markedMutation hooks.
        const changedOk = await listing.reload({ catalogChanged: true });
        expect(changedOk).toBe(true);
        expect(markedPage).toHaveBeenCalledTimes(1);
        expect(markedPage.mock.calls[0]?.[1]).not.toHaveProperty("cursor");
        expect(listing.getSnapshot().marked.page).toBe(0);
        listing.dispose();
    });

    it("refreshes page one automatically on MARKED_CURSOR_STALE and clears selection on success", async () => {
        const firstPage1 = [makeItem("t-1")];
        const refreshedPage1 = [makeItem("t-99")];
        const markedPage = vi
            .fn<DriveListingTransport["markedPage"]>()
            .mockResolvedValueOnce({
                items: firstPage1,
                next_cursor: "c2",
                revision: 1,
            })
            .mockRejectedValueOnce(
                new ApiError("Stale cursor", 409, "MARKED_CURSOR_STALE"),
            )
            .mockResolvedValueOnce({
                items: refreshedPage1,
                next_cursor: null,
                revision: 2,
            });
        const listing = createDriveListing(fakeTransport({ markedPage }));
        listing.syncQuery(baseQuery({ view: "trash", path: "/trash" }));
        await vi.waitFor(() =>
            expect(listing.getSnapshot().marked.pages[0]?.[0]?.id).toBe("t-1"),
        );
        const beforeReset = listing.getSnapshot().selectionReset;

        await listing.nextMarkedPage();
        expect(listing.getSnapshot().marked.pages[0]?.[0]?.id).toBe("t-99");
        expect(listing.getSnapshot().marked.page).toBe(0);
        expect(listing.getSnapshot().marked.retryRefresh).toBe(false);
        expect(listing.getSnapshot().selectionReset).toBe(beforeReset + 1);
        listing.dispose();
    });

    it("retains current page and offers retry if stale page-one refresh fails", async () => {
        const markedPage = vi
            .fn<DriveListingTransport["markedPage"]>()
            .mockResolvedValueOnce({
                items: [makeItem("t-1")],
                next_cursor: "c2",
                revision: 1,
            })
            .mockRejectedValueOnce(
                new ApiError("Stale cursor", 409, "MARKED_CURSOR_STALE"),
            )
            .mockRejectedValueOnce(new ApiError("Server unavailable", 503))
            .mockResolvedValueOnce({
                items: [makeItem("t-2")],
                next_cursor: null,
                revision: 2,
            });
        const listing = createDriveListing(fakeTransport({ markedPage }));
        listing.syncQuery(baseQuery({ view: "trash", path: "/trash" }));
        await vi.waitFor(() =>
            expect(listing.getSnapshot().marked.pages[0]?.[0]?.id).toBe("t-1"),
        );
        const beforeReset = listing.getSnapshot().selectionReset;

        await listing.nextMarkedPage();
        expect(listing.getSnapshot().marked.pages[0]?.[0]?.id).toBe("t-1");
        expect(listing.getSnapshot().marked.retryRefresh).toBe(true);
        expect(listing.getSnapshot().marked.error).toContain(
            "Server unavailable",
        );
        expect(listing.getSnapshot().selectionReset).toBe(beforeReset);

        // Clicking Next retries the refresh and clears selection when the new page 1 arrives.
        await listing.nextMarkedPage();
        expect(listing.getSnapshot().marked.pages[0]?.[0]?.id).toBe("t-2");
        expect(listing.getSnapshot().marked.retryRefresh).toBe(false);
        expect(listing.getSnapshot().marked.error).toBe("");
        expect(listing.getSnapshot().selectionReset).toBe(beforeReset + 1);
        listing.dispose();
    });

    it("cancels pending Next when going back to a cached previous page", async () => {
        const pendingPage3 = deferred<
            Pick<NodePage, "items" | "next_cursor"> & { revision: number }
        >();
        let page3Signal: AbortSignal | undefined;
        const markedPage = vi.fn<DriveListingTransport["markedPage"]>(
            async (_view, query, signal) => {
                if (!query.cursor)
                    return {
                        items: [makeItem("p1")],
                        next_cursor: "c2",
                        revision: 1,
                    };
                if (query.cursor === "c2")
                    return {
                        items: [makeItem("p2")],
                        next_cursor: "c3",
                        revision: 1,
                    };
                page3Signal = signal;
                return pendingPage3.promise;
            },
        );
        const listing = createDriveListing(fakeTransport({ markedPage }));
        listing.syncQuery(baseQuery({ view: "starred", path: "/" }));
        await vi.waitFor(() =>
            expect(listing.getSnapshot().marked.pages).toHaveLength(1),
        );
        await listing.nextMarkedPage();
        expect(listing.getSnapshot().marked.page).toBe(1);

        const nextPromise = listing.nextMarkedPage();
        await vi.waitFor(() => expect(page3Signal).toBeDefined());
        listing.previousMarkedPage();
        expect(page3Signal?.aborted).toBe(true);
        expect(listing.getSnapshot().marked.page).toBe(0);
        expect(listing.getSnapshot().marked.pending).toBeNull();
        pendingPage3.resolve({
            items: [makeItem("p3")],
            next_cursor: null,
            revision: 1,
        });
        await nextPromise;
        expect(listing.getSnapshot().marked.page).toBe(0);
        expect(listing.getSnapshot().marked.pages).toHaveLength(2);
        listing.dispose();
    });

    it("drops items across marked and folder listings and clears selection when requested", async () => {
        const markedPage = vi.fn<DriveListingTransport["markedPage"]>(
            async () => ({
                items: [makeItem("a"), makeItem("b")],
                next_cursor: null,
                revision: 1,
            }),
        );
        const listing = createDriveListing(fakeTransport({ markedPage }));
        listing.syncQuery(baseQuery({ view: "starred", path: "/" }));
        await vi.waitFor(() =>
            expect(listing.getSnapshot().marked.rows.map((r) => r.id)).toEqual([
                "a",
                "b",
            ]),
        );
        const beforeReset = listing.getSnapshot().selectionReset;
        listing.dropItems((item) => item.id === "a", { clearSelection: true });
        expect(listing.getSnapshot().marked.rows.map((r) => r.id)).toEqual([
            "b",
        ]);
        expect(listing.getSnapshot().marked.counts).toBeNull();
        expect(listing.getSnapshot().selectionReset).toBe(beforeReset + 1);
        listing.dispose();
    });

    it("reloads cleanly after dispose() and remount with the same query (React StrictMode)", async () => {
        const nodes = vi.fn(async (): Promise<NodePage> => ({
            items: [makeItem("strict-1", "hello.txt")],
            total: 1,
            offset: 0,
            next_cursor: null,
            folder: {
                ...makeItem("root", "My Files", "folder"),
                breadcrumbs: [],
            },
        }));
        const listing = createDriveListing(fakeTransport({ nodes }));
        const query = baseQuery();
        listing.syncQuery(query);
        await vi.waitFor(() =>
            expect(listing.getSnapshot().pages.rows[0]?.id).toBe("strict-1"),
        );
        expect(nodes).toHaveBeenCalledTimes(1);

        // Simulate StrictMode unmount followed by remount with identical query.
        listing.dispose();
        listing.syncQuery(query);
        await vi.waitFor(() => expect(nodes).toHaveBeenCalledTimes(2));
        expect(listing.getSnapshot().loading).toBe(false);
        expect(listing.getSnapshot().pages.rows[0]?.id).toBe("strict-1");
        listing.dispose();
    });

    it("leaves marked state untouched when dropItems runs with updateMarked: false and drops search items", async () => {
        const markedPage = vi.fn<DriveListingTransport["markedPage"]>(
            async () => ({
                items: [makeItem("m-1"), makeItem("m-2")],
                next_cursor: null,
                revision: 1,
            }),
        );
        const markedCounts = vi.fn<DriveListingTransport["markedCounts"]>(
            async () => ({ total: 2, type_counts: { other: 2 } }),
        );
        const listing = createDriveListing(
            fakeTransport({ markedPage, markedCounts }),
        );
        listing.syncQuery(baseQuery({ view: "starred", path: "/" }));
        await vi.waitFor(() =>
            expect(listing.getSnapshot().marked.counts?.total).toBe(2),
        );
        listing.dropItems((item) => item.id === "m-1", {
            updateMarked: false,
        });
        expect(listing.getSnapshot().marked.rows.map((r) => r.id)).toEqual([
            "m-1",
            "m-2",
        ]);
        expect(listing.getSnapshot().marked.counts?.total).toBe(2);
        expect(listing.getSnapshot().marked.pending).toBeNull();
        listing.dispose();

        const search = vi.fn<DriveListingTransport["search"]>(async () => ({
            query: "hit",
            items: [makeItem("s-1", "hit-1"), makeItem("s-2", "hit-2")],
            total: 2,
            has_more: false,
            next_offset: null,
        }));
        const searchListing = createDriveListing(fakeTransport({ search }));
        searchListing.syncQuery(baseQuery({ path: "/search_hit" }));
        await vi.waitFor(() =>
            expect(searchListing.getSnapshot().search.items).toHaveLength(2),
        );
        searchListing.dropItems((item) => item.id === "s-1", {
            updateMarked: false,
        });
        expect(
            searchListing.getSnapshot().search.items.map((r) => r.id),
        ).toEqual(["s-2"]);
        searchListing.dispose();
    });
});

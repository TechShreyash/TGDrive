import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../shared/api";
import type { NodePage, NodeQuery } from "../../shared/types";
import {
    computeListingKeys,
    createDriveListing,
    deriveDisplayDirectory,
    LISTING_RETRY_NOTICE,
    type DriveListingController,
    type DriveListingQuery,
    type DriveListingTransport,
} from "./driveListing";
import {
    baseQuery,
    deferred,
    fakeTransport,
    folderServer,
    makeItem,
} from "./listingTestHarness";

const folder = (path: string, overrides: Partial<DriveListingQuery> = {}) =>
    baseQuery({ path, positionKey: {}, ...overrides });
const page = (...ids: string[]): NodePage => ({
    items: ids.map((id) => makeItem(id)),
    total: ids.length,
    offset: 0,
    next_cursor: null,
});
/** Row names that would be on screen for `query` right now. */
const shown = (listing: DriveListingController, query: DriveListingQuery) =>
    Object.keys(
        deriveDisplayDirectory(
            listing.getSnapshot(),
            computeListingKeys(query),
            false,
        ).contents,
    );
const settled = async (
    listing: DriveListingController,
    query: DriveListingQuery,
    ...ids: string[]
) => vi.waitFor(() => expect(shown(listing, query)).toEqual(ids));

/** Each folder answers with one row named after it until told otherwise. */
function namedFolders() {
    return vi.fn<DriveListingTransport["nodes"]>(async (query: NodeQuery) =>
        page("in " + query.parent_id),
    );
}

let listing: DriveListingController;
beforeEach(() => vi.useFakeTimers({ toFake: ["setTimeout", "Date"] }));
afterEach(() => {
    listing.dispose();
    vi.unstubAllGlobals();
    vi.useRealTimers();
});

describe("remembered listings", () => {
    it("shows a visited folder at once, then replaces it with the refreshed rows", async () => {
        const nodes = namedFolders();
        listing = createDriveListing(fakeTransport({ nodes }));
        const a = folder("/a");
        const b = folder("/b");
        listing.syncQuery(a);
        await settled(listing, a, "in /a");
        listing.syncQuery(b);
        // The first visit never shows the previous folder's rows.
        expect(shown(listing, b)).toEqual([]);
        await settled(listing, b, "in /b");

        const answer = deferred<NodePage>();
        nodes.mockReturnValueOnce(answer.promise);
        const again = folder("/a");
        listing.syncQuery(again);
        expect(shown(listing, again)).toEqual(["in /a"]);
        expect(listing.getSnapshot().loading).toBe(false);
        await vi.waitFor(() => expect(nodes).toHaveBeenCalledTimes(3));
        answer.resolve(page("in /a", "added elsewhere"));
        await settled(listing, again, "in /a", "added elsewhere");
    });

    it("never shows rows of another sort, filter, search or view", async () => {
        const nodes = namedFolders();
        nodes.mockImplementationOnce(async () => page("first visit"));
        nodes.mockImplementation(() => new Promise(() => {}));
        listing = createDriveListing(
            fakeTransport({
                nodes,
                recent: () => new Promise(() => {}),
                search: () => new Promise(() => {}),
                markedPage: () => new Promise(() => {}),
            }),
        );
        const a = folder("/a");
        listing.syncQuery(a);
        await settled(listing, a, "first visit");
        for (const next of [
            folder("/a", { folderSort: "size" }),
            folder("/a", { folderFilter: "audio" }),
            folder("/search_a"),
            folder("/", { view: "recent" }),
            folder("/", { view: "starred" }),
            folder("/b"),
        ]) {
            listing.syncQuery(next);
            expect(shown(listing, next)).toEqual([]);
            expect(listing.getSnapshot().displayedKey).not.toBe(
                computeListingKeys(next).listingKey,
            );
        }
    });

    it("forgets every listing after a change, a sign-out and a refused share", async () => {
        const nodes = namedFolders();
        const sharedNodes = vi.fn<DriveListingTransport["sharedNodes"]>(
            async (query) => page("shared " + query.parent_id),
        );
        listing = createDriveListing(fakeTransport({ nodes, sharedNodes }));
        const visitBoth = async () => {
            const a = folder("/a");
            const b = folder("/b");
            listing.syncQuery(a);
            await settled(listing, a, "in /a");
            listing.syncQuery(b);
            await settled(listing, b, "in /b");
        };
        await visitBoth();
        await listing.reload();
        const changed = folder("/a");
        listing.syncQuery(changed);
        expect(shown(listing, changed)).toEqual([]);

        await visitBoth();
        listing.syncQuery(folder("/b", { authenticated: false }));
        expect(listing.getSnapshot().pages.rows).toEqual([]);
        const signedIn = folder("/a");
        listing.syncQuery(signedIn);
        expect(shown(listing, signedIn)).toEqual([]);

        const root = folder("/share_root", {
            auth: "token",
            authenticated: false,
        });
        const child = folder("/share_child", {
            auth: "token",
            authenticated: false,
        });
        listing.syncQuery(root);
        await settled(listing, root, "shared /root");
        sharedNodes.mockRejectedValue(
            new ApiError("This link was revoked.", 403),
        );
        listing.syncQuery(child);
        await vi.waitFor(() =>
            expect(listing.getSnapshot().loadFailure).not.toBeNull(),
        );
        const back = { ...root, positionKey: {} };
        listing.syncQuery(back);
        expect(shown(listing, back)).toEqual([]);
    });

    it("restores the page and focus row of Starred while it refreshes", async () => {
        const first = Array.from({ length: 100 }, (_, i) => makeItem("s" + i));
        const markedPage = vi.fn<DriveListingTransport["markedPage"]>(
            async (_view, query) =>
                query.cursor
                    ? {
                          items: [makeItem("last")],
                          next_cursor: null,
                          revision: 1,
                      }
                    : { items: first, next_cursor: "two", revision: 1 },
        );
        listing = createDriveListing(fakeTransport({ markedPage }));
        const starred = folder("/", { view: "starred" });
        listing.syncQuery(starred);
        await vi.waitFor(() =>
            expect(listing.getSnapshot().marked.pages).toHaveLength(1),
        );
        await listing.nextMarkedPage();
        listing.syncQuery(folder("/a"));
        markedPage.mockClear();
        listing.syncQuery(
            folder("/", {
                view: "starred",
                savedPage: 1,
                historicalItem: "last",
            }),
        );
        const { marked } = listing.getSnapshot();
        expect([marked.page, marked.pending]).toEqual([1, "refresh"]);
        expect(marked.pages[1]?.[0]?.id).toBe("last");
        await vi.waitFor(() =>
            expect(listing.getSnapshot().marked.pending).toBeNull(),
        );
        expect(markedPage).toHaveBeenCalledTimes(2);
        expect(listing.getSnapshot().marked.page).toBe(1);
    });

    it("keeps at most twenty listings", async () => {
        listing = createDriveListing(fakeTransport({ nodes: namedFolders() }));
        for (let index = 0; index < 22; index++) {
            const next = folder("/" + index);
            listing.syncQuery(next);
            await settled(listing, next, "in /" + index);
        }
        const recent = folder("/1");
        listing.syncQuery(recent);
        expect(shown(listing, recent)).toEqual(["in /1"]);
        const oldest = folder("/0");
        listing.syncQuery(oldest);
        expect(shown(listing, oldest)).toEqual([]);
    });
});

describe("prefetched folders", () => {
    it("opens from a finished prefetch without a second request", async () => {
        const nodes = namedFolders();
        listing = createDriveListing(fakeTransport({ nodes }));
        const root = folder("/");
        listing.syncQuery(root);
        await settled(listing, root, "in /");
        listing.prefetch(folder("/a"));
        listing.prefetch(folder("/a"));
        await vi.waitFor(() => expect(nodes).toHaveBeenCalledTimes(2));
        expect(nodes.mock.calls[1]?.[2]).toBe(true);
        expect(shown(listing, root)).toEqual(["in /"]);
        const a = folder("/a");
        listing.syncQuery(a);
        await settled(listing, a, "in /a");
        expect(nodes).toHaveBeenCalledTimes(2);
        // A later refresh still works.
        expect(await listing.reload()).toBe(true);
        expect(nodes).toHaveBeenCalledTimes(3);
    });

    it("joins a prefetch that is still running and refreshes an old one", async () => {
        const nodes = namedFolders();
        listing = createDriveListing(fakeTransport({ nodes }));
        const answer = deferred<NodePage>();
        nodes.mockReturnValueOnce(answer.promise);
        listing.prefetch(folder("/a"));
        const a = folder("/a");
        listing.syncQuery(a);
        expect(listing.getSnapshot().loading).toBe(true);
        answer.resolve(page("early"));
        await settled(listing, a, "early");
        expect(nodes).toHaveBeenCalledTimes(1);

        listing.prefetch(folder("/b"));
        await vi.waitFor(() => expect(nodes).toHaveBeenCalledTimes(2));
        await new Promise((resolve) => setImmediate(resolve));
        vi.advanceTimersByTime(6000);
        const b = folder("/b");
        listing.syncQuery(b);
        expect(shown(listing, b)).toEqual(["in /b"]);
        await vi.waitFor(() => expect(nodes).toHaveBeenCalledTimes(3));
    });

    it("loads normally after a failed or outdated prefetch", async () => {
        const nodes = namedFolders();
        listing = createDriveListing(fakeTransport({ nodes }));
        nodes.mockRejectedValueOnce(new ApiError("Log in", 401));
        listing.prefetch(folder("/a"));
        const a = folder("/a");
        listing.syncQuery(a);
        await settled(listing, a, "in /a");

        const outdated = deferred<NodePage>();
        nodes.mockReturnValueOnce(outdated.promise);
        listing.prefetch(folder("/b"));
        await listing.reload();
        outdated.resolve(page("before the change"));
        await new Promise((resolve) => setImmediate(resolve));
        const b = folder("/b");
        listing.syncQuery(b);
        expect(shown(listing, b)).toEqual([]);
        await settled(listing, b, "in /b");
    });

    it("hands the listing requested before sign-in was confirmed to the owner", async () => {
        const nodes = namedFolders();
        listing = createDriveListing(fakeTransport({ nodes }));
        const unknown = folder("/", { authenticated: null });
        listing.syncQuery(unknown);
        listing.prefetch({ ...unknown, authenticated: true });
        expect(listing.getSnapshot().displayedKey).toBe("");
        const owner = { ...unknown, authenticated: true };
        listing.syncQuery(owner);
        await settled(listing, owner, "in /");
        expect(nodes).toHaveBeenCalledTimes(1);
    });

    it("does not prefetch public shares", () => {
        const sharedNodes = vi.fn(async () => page("x"));
        listing = createDriveListing(fakeTransport({ sharedNodes }));
        listing.prefetch(folder("/share_a", { auth: "token" }));
        expect(sharedNodes).not.toHaveBeenCalled();
    });
});

describe("refreshing a long folder", () => {
    it("reloads the first rows and the open page, not every visited row", async () => {
        const nodes = folderServer(5000);
        listing = createDriveListing(fakeTransport({ nodes }));
        const query = folder("/");
        listing.syncQuery(query);
        await vi.waitFor(() =>
            expect(listing.getSnapshot().pages.loaded).toBe(200),
        );
        for (let index = 2; index < 30; index++)
            await listing.ensurePage(index);
        nodes.mockClear();
        await listing.reload();
        expect(
            nodes.mock.calls.map(([{ offset, limit }]) => [offset, limit]),
        ).toEqual([
            [0, 200],
            [2900, 100],
        ]);
        const { rows, total } = listing.getSnapshot().pages;
        expect(rows[2950]?.id).toBe("f-2950");
        expect(total).toBe(5000);
        // An earlier page is loaded again when it is visited.
        expect(rows[1000]).toBeUndefined();
        await listing.ensurePage(10);
        expect(listing.getSnapshot().pages.rows[1000]?.id).toBe("f-1000");
    });

    it("loads every row of the open folder on request", async () => {
        const nodes = folderServer(1300);
        listing = createDriveListing(fakeTransport({ nodes }));
        listing.syncQuery(folder("/"));
        await vi.waitFor(() =>
            expect(listing.getSnapshot().pages.loaded).toBe(200),
        );
        expect(await listing.loadAll()).toHaveLength(1300);
        expect(nodes).toHaveBeenCalledTimes(4);
    });

    it("changes one row in place", async () => {
        listing = createDriveListing(
            fakeTransport({ nodes: folderServer(300) }),
        );
        listing.syncQuery(folder("/"));
        await vi.waitFor(() =>
            expect(listing.getSnapshot().pages.loaded).toBe(200),
        );
        await listing.ensurePage(2);
        const before = listing.getSnapshot().pages.rows;
        listing.updateItem("f-1", { starred: true });
        const after = listing.getSnapshot().pages.rows;
        expect(after[1]?.starred).toBe(true);
        expect(after[2]).toBe(before[2]);
    });
});

describe("a listing refresh that cannot reach the server", () => {
    it("announces it once, waits longer each time and recovers", async () => {
        const nodes = namedFolders();
        const onBackgroundRetryNotice = vi.fn();
        listing = createDriveListing(fakeTransport({ nodes }), {
            onBackgroundRetryNotice,
        });
        const root = folder("/");
        listing.syncQuery(root);
        await settled(listing, root, "in /");
        nodes.mockClear();
        nodes.mockRejectedValue(new ApiError("Offline"));
        expect(await listing.reload()).toBe(false);
        const notices = () =>
            onBackgroundRetryNotice.mock.calls.filter(
                ([message]) => message === LISTING_RETRY_NOTICE,
            ).length;
        let calls = 1;
        for (const wait of [3000, 6000, 12000, 24000, 48000, 60000, 60000]) {
            await vi.advanceTimersByTimeAsync(wait - 1);
            expect(nodes).toHaveBeenCalledTimes(calls);
            await vi.advanceTimersByTimeAsync(1);
            expect(nodes).toHaveBeenCalledTimes(++calls);
        }
        expect(notices()).toBe(1);
        expect(shown(listing, root)).toEqual(["in /"]);

        nodes.mockImplementation(async () => page("back"));
        await vi.advanceTimersByTimeAsync(60000);
        expect(shown(listing, root)).toEqual(["back"]);
        expect(onBackgroundRetryNotice).toHaveBeenLastCalledWith(null);
    });

    it("waits while the tab is hidden", async () => {
        const tab = Object.assign(new EventTarget(), { hidden: true });
        vi.stubGlobal("document", tab);
        const nodes = namedFolders();
        listing = createDriveListing(fakeTransport({ nodes }));
        const root = folder("/");
        listing.syncQuery(root);
        await settled(listing, root, "in /");
        nodes.mockRejectedValueOnce(new ApiError("Offline"));
        await listing.reload();
        await vi.advanceTimersByTimeAsync(600000);
        expect(nodes).toHaveBeenCalledTimes(2);
        tab.hidden = false;
        tab.dispatchEvent(new Event("visibilitychange"));
        await vi.advanceTimersByTimeAsync(0);
        expect(nodes).toHaveBeenCalledTimes(3);
    });
});

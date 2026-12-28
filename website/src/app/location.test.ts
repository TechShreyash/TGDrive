import { describe, expect, it, vi } from "vitest";
import { isSharedPage } from "../shared/types";
import {
    buildAppUrl,
    clearPreviewLocation,
    listingPosition,
    navigateLocation,
    pushPreviewLocation,
    replacePreviewLocation,
    readLocation,
    rememberListing,
    searchHistoryOffset,
    searchHistoryOrigin,
    signInLocation,
    writeSearchOffset,
    type LocationHost,
} from "./location";

function createMemoryLocationHost(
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

describe("Location URL and history.state synchronization", () => {
    it("parses drive views, trash path, shared paths, and settings sections", () => {
        expect(
            readLocation(createMemoryLocationHost("https://drive.test/")),
        ).toMatchObject({
            path: "/",
            view: "files",
            auth: "",
            settingsSection: "cache",
            previewId: "",
            previewFromListing: false,
            returningToListing: false,
            highlightId: "",
        });

        expect(
            readLocation(
                createMemoryLocationHost("https://drive.test/?path=%2Ftrash"),
            ),
        ).toMatchObject({ path: "/trash", view: "trash" });

        expect(
            readLocation(
                createMemoryLocationHost(
                    "https://drive.test/?path=%2Fshare_root&view=starred&auth=tok",
                ),
            ),
        ).toMatchObject({ path: "/share_root", view: "files", auth: "tok" });

        // A visitor's search is a shared page too; the owner's is not.
        expect(
            readLocation(
                createMemoryLocationHost(
                    "https://drive.test/?path=%2Fsearch_a&view=starred&auth=tok",
                ),
            ).view,
        ).toBe("files");
        expect(isSharedPage("/search_a", "tok")).toBe(true);
        expect(isSharedPage("/search_a", "")).toBe(false);

        expect(
            readLocation(
                createMemoryLocationHost(
                    "https://drive.test/?view=settings&section=regional",
                ),
            ),
        ).toMatchObject({ view: "settings", settingsSection: "regional" });

        expect(
            readLocation(
                createMemoryLocationHost(
                    "https://drive.test/?view=settings&section=webdav",
                ),
            ).settingsSection,
        ).toBe("webdav");

        for (const section of ["bot-imports", "transfers"])
            expect(
                readLocation(
                    createMemoryLocationHost(
                        `https://drive.test/?view=settings&section=${section}#bot-mode`,
                    ),
                ),
            ).toMatchObject({
                view: "settings",
                settingsSection: "bot-imports",
            });

        expect(
            readLocation(
                createMemoryLocationHost(
                    "https://drive.test/?view=settings&section=unknown",
                ),
            ),
        ).toMatchObject({ view: "settings", settingsSection: "cache" });

        expect(
            readLocation(
                createMemoryLocationHost("https://drive.test/?view=bogus"),
            ).view,
        ).toBe("files");
    });

    it("sanitizes listingPosition and search history values", () => {
        expect(
            listingPosition({
                tgdriveListing: {
                    page: 3,
                    focus: "item-9",
                    sort: "size",
                    order: "desc",
                    filter: "docs",
                    query: "report",
                },
            }),
        ).toEqual({
            page: 3,
            focus: "item-9",
            sort: "size",
            order: "desc",
            filter: "docs",
            query: "report",
        });

        expect(
            listingPosition({
                tgdriveListing: {
                    page: -2,
                    focus: 123,
                    sort: "invalid",
                    order: "sideways",
                    filter: "unknown",
                    query: null,
                },
            }),
        ).toEqual({
            page: 0,
            focus: "",
            sort: undefined,
            order: undefined,
            filter: undefined,
            query: "",
        });

        expect(searchHistoryOffset({ tgdriveSearchOffset: 200 })).toBe(200);
        expect(searchHistoryOffset({ tgdriveSearchOffset: 150 })).toBe(0);
        expect(searchHistoryOffset({ tgdriveSearchOffset: -100 })).toBe(0);
        expect(searchHistoryOrigin({ tgdriveSearchOrigin: "/abc" })).toBe(
            "/abc",
        );
        expect(searchHistoryOrigin({ tgdriveSearchOrigin: 42 })).toBeNull();
    });

    it("remembers listing updates without redundant replaceState calls and clears focus on page change", () => {
        const host = createMemoryLocationHost(
            "https://drive.test/?view=starred",
        );
        const replaceSpy = vi.spyOn(host, "replaceState");

        rememberListing({ page: 1, focus: "row-1", sort: "name" }, host);
        expect(replaceSpy).toHaveBeenCalledTimes(1);
        expect(listingPosition(host.state)).toMatchObject({
            page: 1,
            focus: "row-1",
            sort: "name",
        });

        // No-op when values match.
        rememberListing({ page: 1, focus: "row-1", sort: "name" }, host);
        expect(replaceSpy).toHaveBeenCalledTimes(1);

        // Changing page without specifying focus clears focus.
        rememberListing({ page: 2 }, host);
        expect(listingPosition(host.state)).toMatchObject({
            page: 2,
            focus: "",
            sort: "name",
        });

        // Explicit focus on page change is preserved.
        rememberListing({ page: 3, focus: "row-99" }, host);
        expect(listingPosition(host.state)).toMatchObject({
            page: 3,
            focus: "row-99",
        });
    });

    it("builds URLs and pushes/replaces navigation and preview state", () => {
        expect(buildAppUrl("/", "files")).toBe("/");
        expect(buildAppUrl("/trash", "trash")).toBe("/?path=%2Ftrash");
        expect(buildAppUrl("/search_hello", "files")).toBe(
            "/?path=%2Fsearch_hello",
        );
        expect(buildAppUrl("/", "settings", "", "transfers")).toBe(
            "/?view=settings&section=transfers",
        );

        const host = createMemoryLocationHost("https://drive.test/");
        const navigated = navigateLocation(
            host,
            "/folder1",
            "files",
            "auth1",
            false,
            { tgdriveHighlight: "file1" },
        );
        expect(host.href).toBe(
            "https://drive.test/?path=%2Ffolder1&auth=auth1",
        );
        expect(navigated).toMatchObject({
            path: "/folder1",
            auth: "auth1",
            highlightId: "file1",
        });

        // Push preview from listing preserves existing state.
        rememberListing({ page: 2, focus: "file1" }, host);
        pushPreviewLocation(host, "file1", "/folder1", false);
        expect(host.href).toBe(
            "https://drive.test/?path=%2Ffolder1&auth=auth1&preview=file1",
        );
        expect(readLocation(host).previewFromListing).toBe(true);
        expect(listingPosition(host.state).page).toBe(2);

        // Recent preview resets query to item's folder path and clean state.
        pushPreviewLocation(host, "file2", "/other", true);
        expect(host.href).toBe(
            "https://drive.test/?path=%2Fother&preview=file2",
        );
        expect(host.state).toEqual({ tgdrivePreview: true });

        // The next file replaces the entry, so Back still leads to the list.
        expect(replacePreviewLocation(host, "file3").previewId).toBe("file3");
        expect(host.href).toBe(
            "https://drive.test/?path=%2Fother&preview=file3",
        );
        expect(host.state).toEqual({ tgdrivePreview: true });
        replacePreviewLocation(host, "file4", "/third");
        expect(host.href).toBe(
            "https://drive.test/?path=%2Fthird&preview=file4",
        );

        // Replacing preview URL strips preview param and clears state when not going back.
        const directHost = createMemoryLocationHost(
            "https://drive.test/?path=%2Fother&preview=file2",
        );
        const cleared = clearPreviewLocation(directHost);
        expect(cleared).not.toBeNull();
        expect(directHost.href).toBe("https://drive.test/?path=%2Fother");
        expect(cleared?.previewId).toBe("");

        // When tgdrivePreview is set, clearPreviewLocation triggers history.back().
        const backSpy = vi.spyOn(host, "back");
        expect(clearPreviewLocation(host)).toBeNull();
        expect(backSpy).toHaveBeenCalledOnce();
    });

    it("writes search offset into history.state without dropping existing keys", () => {
        const host = createMemoryLocationHost(
            "https://drive.test/?path=%2Fsearch_docs",
            { tgdriveSearchOrigin: "/abc" },
        );
        writeSearchOffset(100, host);
        expect(host.state).toEqual({
            tgdriveSearchOrigin: "/abc",
            tgdriveSearchOffset: 100,
        });
        expect(searchHistoryOffset(host.state)).toBe(100);
    });

    it("opens the sign-in form of an open demo and removes it after signing in", () => {
        const host = createMemoryLocationHost(
            "https://drive.test/?view=starred",
            { tgdriveListing: { page: 2 } },
        );
        expect(readLocation(host).signIn).toBe(false);
        expect(signInLocation(true, host).signIn).toBe(true);
        expect(host.href).toBe("https://drive.test/?signin=1");
        expect(signInLocation(false, host)).toMatchObject({
            signIn: false,
            path: "/",
        });
        expect(host.href).toBe("https://drive.test/");
        // Older bot messages link to a place on a page that needs the sign-in.
        const settings = createMemoryLocationHost(
            "https://drive.test/?view=settings&section=transfers#bot-mode",
        );
        expect(signInLocation(false, settings).settingsSection).toBe(
            "bot-imports",
        );
        // Every link inside the drive leaves the form.
        expect(buildAppUrl("/", "files")).not.toContain("signin");
    });
});

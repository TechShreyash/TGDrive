import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MantineProvider } from "@mantine/core";
import { afterAll, beforeAll, describe, expect, it, vi } from "vitest";
import FileBrowser from "./FileBrowser";
import type { ListingViewModel } from "./useDriveListing";
import type { DriveItem } from "../../shared/types";

const sampleFile = (id: string, name = `${id}.txt`): DriveItem =>
    ({
        id,
        name,
        path: "/",
        type: "file",
        size: 1024,
        upload_date: "2026-01-01T00:00:00Z",
    }) as DriveItem;

function makeListing(
    overrides: Partial<ListingViewModel> = {},
): ListingViewModel {
    return {
        listingKey: "key-1",
        selectionKey: "key-1",
        folderKey: "files/",
        directory: { contents: {} },
        rows: [],
        serverManaged: true,
        sort: "name",
        order: "asc",
        onSort: vi.fn(),
        filter: "all",
        onFilter: vi.fn(),
        isPublic: false,
        isTrash: false,
        isStarred: false,
        isRecent: false,
        isSearch: false,
        searchQuery: "",
        loading: false,
        typePending: false,
        sortPending: false,
        staleTypeRows: false,
        typeError: "",
        error: "",
        onRetryType: vi.fn(),
        highlightId: "",
        pageRestore: { page: 0 },
        onItemFocus: vi.fn(),
        pagination: {
            kind: "offset",
            page: 0,
            pageSize: 100,
            offset: 0,
            total: 0,
            hasMore: false,
            pending: false,
            refreshing: false,
            error: "",
            complete: true,
            onPrevious: vi.fn(),
            onNext: vi.fn(),
        },
        ...overrides,
    };
}

function renderBrowser(listing: ListingViewModel) {
    return renderToStaticMarkup(
        createElement(
            MantineProvider,
            null,
            createElement(FileBrowser, {
                listing,
                auth: "",
                shareRefreshKey: "0",
                thumbnailsPaused: false,
                onClearSearch: vi.fn(),
                onUpload: vi.fn(),
                onOpen: vi.fn(),
                onDialog: vi.fn(),
                onAction: vi.fn(),
            }),
        ),
    );
}

describe("FileBrowser ListingViewModel seam", () => {
    beforeAll(() => {
        vi.stubGlobal("document", {
            body: {},
            addEventListener: () => {},
            removeEventListener: () => {},
        });
        vi.stubGlobal("window", {
            addEventListener: () => {},
            removeEventListener: () => {},
            matchMedia: () => ({
                matches: false,
                media: "",
                onchange: null,
                addEventListener: () => {},
                removeEventListener: () => {},
                addListener: () => {},
                removeListener: () => {},
                dispatchEvent: () => false,
            }),
        });
    });

    afterAll(() => {
        vi.unstubAllGlobals();
    });

    it("renders offset-paged folder items and count", () => {
        const items = [sampleFile("a"), sampleFile("b")];
        const html = renderBrowser(
            makeListing({
                rows: items,
                pagination: {
                    kind: "offset",
                    page: 0,
                    pageSize: 100,
                    offset: 0,
                    total: 2,
                    hasMore: false,
                    pending: false,
                    refreshing: false,
                    error: "",
                    complete: true,
                    onPrevious: vi.fn(),
                    onNext: vi.fn(),
                },
            }),
        );
        expect(html).toContain("a.txt");
        expect(html).toContain("b.txt");
        expect(html).toContain("2 items");
    });

    it("renders cursor-paged Starred items with ADR 0001 range and retry state", () => {
        const items = [sampleFile("s1", "star.pdf")];
        const html = renderBrowser(
            makeListing({
                isStarred: true,
                rows: items,
                pagination: {
                    kind: "cursor",
                    page: 0,
                    pageSize: 100,
                    offset: 0,
                    total: 250,
                    hasMore: true,
                    pending: false,
                    refreshing: false,
                    error: "Catalog changed",
                    complete: false,
                    onPrevious: vi.fn(),
                    onNext: vi.fn(),
                },
            }),
        );
        expect(html).toContain("star.pdf");
        expect(html).toContain("Showing 1–1 of 250");
        expect(html).toContain("Catalog changed");
        expect(html).toContain("Try Again");
    });

    it("renders search pagination with offset range and capped notice", () => {
        const items = [sampleFile("r1", "match.txt")];
        const html = renderBrowser(
            makeListing({
                isSearch: true,
                rows: items,
                pagination: {
                    kind: "search",
                    page: 0,
                    pageSize: 100,
                    offset: 100,
                    hasMore: true,
                    capped: true,
                    pending: false,
                    refreshing: false,
                    error: "",
                    complete: false,
                    onPrevious: vi.fn(),
                    onNext: vi.fn(),
                },
            }),
        );
        expect(html).toContain("match.txt");
        expect(html).toContain("Showing 101–101 · More available");
        expect(html).toContain("More than 1,000 matches");
        expect(html).toContain("Previous Results");
        expect(html).toContain("Next Results");
    });

    it("renders local fallback for non-paged public views", () => {
        const a = sampleFile("a", "alpha.txt");
        const b = sampleFile("b", "beta.txt");
        const html = renderBrowser(
            makeListing({
                isPublic: true,
                serverManaged: false,
                directory: { contents: { b, a } },
                rows: [],
                pagination: {
                    kind: "local",
                    page: 0,
                    pageSize: 100,
                    offset: 0,
                    hasMore: false,
                    pending: false,
                    refreshing: false,
                    error: "",
                    complete: true,
                    onPrevious: vi.fn(),
                    onNext: vi.fn(),
                },
            }),
        );
        expect(html.indexOf("alpha.txt")).toBeLessThan(
            html.indexOf("beta.txt"),
        );
        expect(html).toContain("2 items · Read-only");
    });
});

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import TransferPanel from "./TransferPanel";
import { rowVersion } from "./TransferRow";
import { summarizeRunning } from "./transferBatches";
import { transfers, type Transfer, type TransferAction } from "./transfers";

const file = (change: Partial<Transfer> = {}): Transfer => ({
    key: "file",
    name: "Photo.jpg",
    size: 100,
    total: 100,
    current: 40,
    lastModified: 0,
    destination: "/",
    initiatedHere: true,
    state: "uploading",
    stage: "uploading",
    phase: "Uploading to Telegram",
    jobId: "job",
    ...change,
});
const inFolder = (change: Partial<Transfer> = {}): Transfer =>
    file({
        folderUpload: {
            id: "folder",
            name: "Holiday",
            root_path: "/holiday",
            created_at: 1,
        },
        relativePath: "Holiday/Photo.jpg",
        ...change,
    });
const failed = (key: string) =>
    inFolder({ key, jobId: key, state: "error", phase: "Upload failed" });

function render(items: Transfer[], expandedPage: boolean) {
    return renderToStaticMarkup(
        createElement(TransferPanel, {
            items,
            expandedPage,
            onError: () => {},
            onLocate: () => {},
        }),
    );
}
/** Class names of the parts of a row, in the order they are drawn. */
function parts(html: string) {
    return [
        "transfer-state-icon",
        "transfer-item-title",
        "transfer-batch-percent",
        "transfer-row-status",
        "transfer-row-details",
        "transfer-item-actions",
        "<progress",
    ].map((name) => html.split(name).length - 1);
}
/** The markup of the right-hand buttons of the first row. */
function actionsOf(html: string) {
    return (
        /<div class="transfer-item-actions">(.*?)<\/div>/.exec(html)?.[1] ?? ""
    );
}
function statusOf(html: string) {
    return (
        /<div class="transfer-row-status"[^>]*>(.*?)<div class="transfer-row-details"/.exec(
            html,
        )?.[1] ?? ""
    );
}

beforeEach(() => {
    vi.stubGlobal("window", {
        history: { state: null },
        matchMedia: () => ({ matches: false }),
    });
    vi.stubGlobal("document", { createElement: () => ({}) });
});
afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
});

describe.each([
    ["Transfers page", true],
    ["floating panel", false],
])("transfer rows on the %s", (_name, page) => {
    it("draws files and folders with the same parts", () => {
        const single = render([file()], page);
        expect(parts(single)).toEqual([1, 1, 1, 1, 1, 1, 1]);
        expect(parts(render([inFolder()], page))).toEqual(parts(single));
    });

    it("puts Retry (X) beside Cancel without another row", () => {
        const before = render([inFolder(), inFolder({ key: "b" })], page);
        const after = render([inFolder(), failed("b"), failed("c")], page);
        expect(parts(after)).toEqual(parts(before));
        expect(actionsOf(before)).not.toContain("Retry");
        const actions = actionsOf(after);
        expect(actions).toContain("Retry (2)</span>");
        expect(actions).toContain(
            'aria-label="Retry (2) failed in Holiday" title="Retry Failed Files"',
        );
        expect(actions.indexOf("Retry (2)")).toBeLessThan(
            actions.indexOf("Cancel Upload of Holiday"),
        );
        expect(statusOf(after)).toContain("2 failed");
    });

    it("asks for the original on the status line", () => {
        const html = render(
            [file({ jobId: undefined, state: "awaiting_file" })],
            page,
        );
        expect(statusOf(html)).toContain("Choose File");
        expect(actionsOf(html)).not.toContain("Choose");
    });

    it("keeps counts and the way to the files of a stopped extraction", () => {
        const extraction = (change: Partial<Transfer>) =>
            render(
                [
                    file({
                        kind: "extract",
                        name: "Photos.zip",
                        state: "error",
                        phase: "Extraction failed",
                        archiveFiles: {
                            total: 40,
                            saved: 12,
                            skipped: { empty: 2, link: 1 },
                        },
                        ...change,
                    }),
                ],
                page,
            );
        const show = "Show Photos.zip in folder";
        const stopped = extraction({ error: "The archive is damaged." });
        expect(statusOf(stopped)).toContain("12 of 40 files saved · 3 skipped");
        expect(statusOf(stopped)).toContain("The archive is damaged.");
        expect(actionsOf(stopped)).toContain(show);
        expect(actionsOf(stopped)).toContain("Retry Photos.zip");
        const nothing = extraction({ archiveFiles: { total: 1, saved: 0 } });
        expect(statusOf(nothing)).toContain("0 of 1 file saved");
        expect(actionsOf(nothing)).not.toContain(show);
        // The floating panel leaves once nothing needs attention.
        if (!page) return;
        const cancelled = extraction({ state: "cancelled" });
        expect(statusOf(cancelled)).toContain("12 of 40 files saved");
        expect(actionsOf(cancelled)).toContain(show);
        const complete = extraction({ state: "completed" });
        expect(statusOf(complete)).toContain("3 skipped");
        expect(statusOf(complete)).not.toContain("saved");
    });

    it("disables the buttons whose request is on its way", () => {
        const pending = new Set<string>();
        vi.spyOn(transfers, "isPending").mockImplementation(
            (action: TransferAction, target = "") =>
                pending.has(action + ":" + target),
        );
        const button = (html: string, label: string) => {
            const at = html.indexOf(`aria-label="${label}"`);
            expect(at, label).toBeGreaterThan(-1);
            return html.slice(at, html.indexOf(">", at));
        };
        const rows = [
            file({ state: "error", phase: "Upload failed" }),
            inFolder({ key: "a" }),
            failed("b"),
        ];
        const labels = {
            "retry:file": "Retry Photo.jpg",
            "cancel:file": "Cancel Photo.jpg",
            "retryBatch:folder": "Retry (1) failed in Holiday",
            "cancelBatch:folder": "Cancel Upload of Holiday",
        };
        const idle = render(rows, page);
        for (const label of Object.values(labels))
            expect(button(idle, label)).not.toContain("disabled");
        for (const [action, label] of Object.entries(labels)) {
            pending.clear();
            pending.add(action);
            const html = render(rows, page);
            expect(button(html, label)).toContain(
                'disabled="" aria-busy="true"',
            );
            expect(html.split('aria-busy="true"')).toHaveLength(2);
        }
        pending.clear();
        pending.add("cancelAll:");
        expect(render(rows, page)).toMatch(
            /disabled="" aria-busy="true"[^>]*>.*?Cancel All/,
        );
    });
});

describe("work for each progress update", () => {
    const version = (item: Transfer, now = 1000) => rowVersion({ item, now });

    it("does not draw finished and waiting rows again", () => {
        for (const item of [
            file({ state: "completed" }),
            file({ state: "queued", jobId: undefined }),
            file({ state: "error" }),
        ])
            expect(version(item, 5000)).toBe(version(item));
        const counting = file({ serverStatus: "queued", retryAt: 9 });
        expect(version(counting, 5000)).not.toBe(version(counting));
    });

    it("draws a row again after a change to the same item", () => {
        const item = file();
        const seen = new Set([version(item)]);
        item.current = 50;
        seen.add(version(item));
        item.error = "Telegram failed";
        seen.add(version(item));
        vi.spyOn(transfers, "isPending").mockReturnValue(true);
        seen.add(version(item));
        expect(seen.size).toBe(4);
    });

    it("summarizes only the transfers that are running", () => {
        const rows = [
            file({ key: "done", state: "completed" }),
            file({ key: "later", state: "queued", jobId: undefined }),
            file({ key: "now" }),
            failed("failed"),
        ];
        expect(summarizeRunning(rows, 1000).map(({ id }) => id)).toEqual([
            "now",
        ]);
    });
});

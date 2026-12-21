import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import SelectAllCheckbox, {
    pageSelectionState,
    togglePageSelection,
} from "./SelectAllCheckbox";
import type { DriveItem } from "../../shared/types";

const items = [
    { id: "a", name: "a.txt", path: "/", type: "file", size: 1 },
    { id: "b", name: "b.txt", path: "/", type: "file", size: 2 },
] as DriveItem[];

describe("SelectAllCheckbox helpers", () => {
    it("computes empty, partial, and full selection states", () => {
        expect(pageSelectionState([], new Set(["a"]))).toEqual({
            allSelected: false,
            indeterminate: false,
        });
        expect(pageSelectionState(items, new Set())).toEqual({
            allSelected: false,
            indeterminate: false,
        });
        expect(pageSelectionState(items, new Set(["a"]))).toEqual({
            allSelected: false,
            indeterminate: true,
        });
        expect(pageSelectionState(items, new Set(["a", "b"]))).toEqual({
            allSelected: true,
            indeterminate: false,
        });
    });

    it("toggles only items on the current page and preserves off-page ids", () => {
        expect([
            ...togglePageSelection(items, new Set(["off-page"]), true),
        ]).toEqual(["off-page", "a", "b"]);
        expect([
            ...togglePageSelection(
                items,
                new Set(["off-page", "a", "b"]),
                false,
            ),
        ]).toEqual(["off-page"]);
    });

    it("renders accessible label and optional className", () => {
        const html = renderToStaticMarkup(
            createElement(SelectAllCheckbox, {
                visibleItems: items,
                selected: new Set(["a", "b"]),
                onChange: () => {},
                className: "grid-select-all",
            }),
        );
        expect(html).toContain('class="grid-select-all file-checkbox-target"');
        expect(html).toContain('aria-label="Select All Files on This Page"');
        expect(html).toContain('checked=""');
    });
});

import { renderToStaticMarkup } from "react-dom/server";
import { expect, it, vi } from "vitest";
import FileRow, { type FileRowProps } from "./FileRow";
import { makeItem } from "./listingTestHarness";

const handlers: FileRowProps["handlers"] = {
    onClick: vi.fn(),
    onDoubleClick: vi.fn(),
    onContextMenu: vi.fn(),
    onKeyDown: vi.fn(),
    onFocus: vi.fn(),
    onIntent: vi.fn(),
    onToggle: vi.fn(),
    onOpen: vi.fn(),
    onLocate: vi.fn(),
    onStar: vi.fn(),
    onAction: vi.fn(),
    showDialog: vi.fn(),
    closeItemMenus: vi.fn(),
};
const row = (change: Partial<FileRowProps> = {}) =>
    renderToStaticMarkup(
        <table>
            <tbody>
                <FileRow
                    item={makeItem("plans", "Plans", "folder")}
                    index={0}
                    grid={false}
                    compact={false}
                    auth=""
                    selected={false}
                    selecting={false}
                    share=""
                    thumbnailsPaused={false}
                    directoryReadOnly={false}
                    isPublic={false}
                    isTrash={false}
                    isStarred={false}
                    isRecent={false}
                    showLocation={false}
                    canLocate={false}
                    canStar
                    timezone="UTC"
                    handlers={handlers}
                    {...change}
                />
            </tbody>
        </table>,
    );

it("leaves the actions out of the page until a row's menu opens", () => {
    const html = row();
    expect(html).toContain('aria-label="Actions for Plans"');
    expect(html).not.toContain("Move to Trash");
});

it("names the keys that work on a row", () => {
    const keys = (html: string) => /aria-keyshortcuts="(.*?)"/.exec(html)?.[1];
    expect(keys(row())).toBe("Shift+F10 Space F2 Delete");
    expect(keys(row({ isTrash: true }))).toBe("Shift+F10 Space Delete");
    // Nothing can be selected or changed in a shared folder.
    expect(keys(row({ isPublic: true }))).toBe("Shift+F10");
});

it("starts a visitor's search location at the shared folder", () => {
    const location = (isPublic: boolean, parent_names?: string[]) =>
        /class="search-result-location"[^>]*>([^<]*)/.exec(
            row({
                item: { ...makeItem("a", "a.jpg"), parent_names },
                showLocation: true,
                isPublic,
            }),
        )?.[1];
    expect(location(false, ["Trips", "Rome"])).toBe("My Files / Trips / Rome");
    expect(location(true, ["Trips", "Rome"])).toBe("Trips / Rome");
    // A link to the whole drive has no folder name to show.
    expect(location(true, [])).toBe("Shared Files");
});

it("shows the selection and what a row is shared through", () => {
    const html = row({
        selected: true,
        selecting: true,
        share: "Shared Through Parent Folder",
    });
    expect(html).toContain('class="file-row selected"');
    expect(html).toContain('aria-label="Select Plans"');
    expect(html).toContain('title="Shared Through Parent Folder"');
});

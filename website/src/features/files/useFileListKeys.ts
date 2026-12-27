import {
    useCallback,
    useLayoutEffect,
    useRef,
    type FocusEvent,
    type KeyboardEvent,
    type PointerEvent,
} from "react";
import type { DriveItem } from "../../shared/types";
import { createTypeToFind, movedRow } from "./fileListKeys";

const NAME = ".item-name-button";
const CHECKBOX = ".file-checkbox-target input";
const MENU_BUTTON = ".item-actions > summary";

function focusRow(row: Element | undefined, control = NAME) {
    const target =
        row?.querySelector<HTMLElement>(control) ??
        row?.querySelector<HTMLElement>(NAME);
    if (!row || !target) return;
    target.focus({ preventScroll: true });
    row.scrollIntoView({ block: "nearest" });
}

/** Arrow keys, Home and End inside an open row menu. */
function moveInMenu(event: KeyboardEvent, menu: Element) {
    const entries = [
        ...menu.querySelectorAll<HTMLElement>(":is(button, a):not([disabled])"),
    ];
    const current = entries.indexOf(event.target as HTMLElement);
    const next =
        event.key === "ArrowDown"
            ? (current + 1) % entries.length
            : event.key === "ArrowUp"
              ? (current <= 0 ? entries.length : current) - 1
              : event.key === "Home"
                ? 0
                : event.key === "End"
                  ? entries.length - 1
                  : -1;
    if (next < 0) return;
    event.preventDefault();
    entries[next]?.focus();
}

export interface FileListKeysOptions {
    /** Changes with the folder, its order and its page. */
    listKey: string;
    items: readonly DriveItem[];
    /** Whether `items` are this list's rows, not a gap while it loads. */
    ready: boolean;
    grid: boolean;
    /** Only moving and finding work in a shared folder. */
    readOnly: boolean;
    onToggle: (item: DriveItem) => void;
    onExtend: (from: DriveItem, to: DriveItem, event: Event) => void;
    onSelectAll: () => void;
    onRename: (item: DriveItem) => void;
    onRemove: (item: DriveItem) => void;
}

/**
 * File manager keys for the rows of a list. Every control stays in the Tab
 * order, so nothing depends on knowing these keys.
 */
export function useFileListKeys(options: FileListKeysOptions) {
    const latest = useRef(options);
    latest.current = options;
    const region = useRef<HTMLDivElement>(null);
    const finder = useRef(createTypeToFind());
    const spaceHandled = useRef(false);
    const lastRow = useRef<{ list: string; id: string; index: number }>(null);

    const { listKey, items, ready } = options;
    useLayoutEffect(() => {
        const last = lastRow.current;
        if (!last) return;
        if (last.list !== listKey) {
            lastRow.current = null;
            return;
        }
        if (!ready || items.some((item) => item.id === last.id)) return;
        lastRow.current = null;
        // The focused row was moved or trashed. Continue from the row that
        // took its place instead of from the top of the page.
        const focused = document.activeElement;
        if (focused && focused !== document.body) return;
        const rows = region.current?.querySelectorAll(".file-row");
        if (rows?.length) focusRow(rows[Math.min(last.index, rows.length - 1)]);
        else region.current?.focus({ preventScroll: true });
    }, [listKey, items, ready]);

    const onFocus = useCallback((event: FocusEvent<HTMLElement>) => {
        const id = (event.target as Element).closest<HTMLElement>(".file-row")
            ?.dataset.itemId;
        const { items, listKey } = latest.current;
        const index = items.findIndex((item) => item.id === id);
        if (id && index >= 0) lastRow.current = { list: listKey, id, index };
    }, []);

    const onPointerDown = useCallback((event: PointerEvent<HTMLElement>) => {
        if (!(event.target as Element).closest(".file-row"))
            lastRow.current = null;
    }, []);

    const onKeyDown = useCallback((event: KeyboardEvent<HTMLElement>) => {
        if (
            event.defaultPrevented ||
            event.nativeEvent.isComposing ||
            event.altKey
        )
            return;
        const target = event.target as HTMLElement;
        const menu = target.closest(".action-menu");
        if (menu) {
            moveInMenu(event, menu);
            return;
        }
        const row = target.closest<HTMLElement>(".file-row");
        const control = [NAME, CHECKBOX, MENU_BUTTON].find((selector) =>
            target.matches(selector),
        );
        const { items, grid, readOnly, ...actions } = latest.current;
        const index = items.findIndex(
            (item) => item.id === row?.dataset.itemId,
        );
        const item = items[index];
        if (!row || !control || !item) return;
        const rows = [
            ...event.currentTarget.querySelectorAll<HTMLElement>(".file-row"),
        ];
        const { key } = event;
        const command = event.ctrlKey || event.metaKey;

        if (key === "Delete" || (event.metaKey && key === "Backspace")) {
            if (readOnly || event.repeat || event.shiftKey) return;
            event.preventDefault();
            actions.onRemove(item);
            return;
        }
        if (command) {
            if (key.toLowerCase() !== "a" || event.shiftKey || readOnly) return;
            event.preventDefault();
            actions.onSelectAll();
            return;
        }
        if (key === "F2") {
            if (readOnly) return;
            event.preventDefault();
            actions.onRename(item);
            return;
        }
        const openMenu = target.closest("details[open]");
        if (key === "ArrowDown" && control === MENU_BUTTON && openMenu) {
            event.preventDefault();
            openMenu
                .querySelector<HTMLElement>(
                    ".action-menu :is(button, a):not([disabled])",
                )
                ?.focus();
            return;
        }
        const next = movedRow(
            key,
            index,
            items.length,
            grid
                ? rows.map((entry) => entry.getBoundingClientRect())
                : undefined,
        );
        if (next !== null) {
            event.preventDefault();
            focusRow(rows[next], control);
            const to = items[next];
            if (event.shiftKey && !readOnly && to)
                actions.onExtend(item, to, event.nativeEvent);
            return;
        }
        if (key === " " && !finder.current.typing()) {
            // Enter opens. Space selects, except on controls with their own use
            // for it and in shared folders, where nothing can be selected.
            if (readOnly || control !== NAME) return;
            event.preventDefault();
            spaceHandled.current = true;
            if (!event.repeat) actions.onToggle(item);
            return;
        }
        // "/" opens search everywhere in the drive.
        if ([...key].length !== 1 || key === "/") return;
        const found = finder.current.find(
            key,
            items.map((entry) => entry.name),
            index,
        );
        if (key === " ") spaceHandled.current = true;
        if (key === " " || found !== null) event.preventDefault();
        if (found !== null) focusRow(rows[found], control);
    }, []);

    const onKeyUp = useCallback((event: KeyboardEvent<HTMLElement>) => {
        // Firefox presses a button when Space is released.
        if (event.key !== " " || !spaceHandled.current) return;
        spaceHandled.current = false;
        event.preventDefault();
    }, []);

    return { region, onFocus, onPointerDown, onKeyDown, onKeyUp };
}

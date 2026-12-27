import {
    useCallback,
    useEffect,
    useMemo,
    useRef,
    useState,
    type MouseEvent as ReactMouseEvent,
    type PointerEvent as ReactPointerEvent,
} from "react";
import {
    createChange,
    createSelection,
    definePrimitive,
    type ChangeDetails,
} from "@ui-sdk/core";
import { usePrimitive } from "@ui-sdk/react/primitive";
import type { DriveItem } from "../../shared/types";

const TOUCH_HOLD_MS = 500;
const TOUCH_MOVE_PX = 10;
export const ROW_CONTROL =
    "button:not(.item-name-button),a,input,label,summary,details";

const fileSelection = definePrimitive({
    name: "file-selection",
    options: { value: "list", order: "list", onValueChange: "callback" },
    controlled: ["value"],
    state: (options: {
        value: string[];
        order: string[];
        onValueChange: (
            value: string[],
            details: ChangeDetails<"item-press">,
        ) => void;
    }) => ({ value: options.value }),
    sync: (options) => ({ value: options.value }),
    api: (context) => {
        const change = createChange(context);
        return createSelection(context, {
            key: "value",
            order: () => context.options().order,
            multiple: () => true,
            set: (value, details) => change("value", value, details),
        });
    },
    slots: (slot) => ({ root: slot({}) }),
});

/** The selection without items that were just moved, trashed or deleted. */
export function withoutRemoved(
    selected: Set<string>,
    records: ReadonlyMap<string, DriveItem>,
    removed: (item: DriveItem) => boolean,
): Set<string> {
    const next = [...selected].filter((id) => {
        const item = records.get(id);
        return !item || !removed(item);
    });
    return next.length === selected.size ? selected : new Set(next);
}

export type SelectionMode = "manual" | "shortcut" | null;

export function useFileSelection({
    allItems,
    visibleItems,
    listingKey,
    selectionKey,
    selectionReset,
    removed,
    keepsSelection,
    rowsComplete,
    isPublic,
    page,
    filter,
    sort,
    order,
    resultOffset,
    onOpen,
    isTrash,
    onTouchHoldStart,
}: {
    allItems: readonly DriveItem[];
    visibleItems: readonly DriveItem[];
    listingKey: string;
    selectionKey: string;
    selectionReset?: number;
    /** Matches the items that were just moved, trashed or deleted. */
    removed?: ((item: DriveItem) => boolean) | null;
    /** Whether a selection outlives the page it was made on. */
    keepsSelection: boolean;
    /** Whether `allItems` is everything, so a missing item no longer exists. */
    rowsComplete: boolean;
    isPublic: boolean;
    page: number;
    filter: string;
    sort: string;
    order: string;
    resultOffset?: number;
    onOpen: (item: DriveItem) => void;
    isTrash: boolean;
    onTouchHoldStart?: () => void;
}) {
    const [selected, setSelected] = useState<Set<string>>(new Set());
    const [selectionMode, setSelectionMode] = useState<SelectionMode>(null);
    const [selectedRecords, setSelectedRecords] = useState(
        new Map<string, DriveItem>(),
    );
    const selectButton = useRef<HTMLButtonElement>(null);
    const doneSelectingButton = useRef<HTMLButtonElement>(null);
    const pointerKind = useRef("");
    const touchHold = useRef<{
        id: number;
        x: number;
        y: number;
        timer: number;
    } | null>(null);
    const suppressHoldClick = useRef(false);
    const selectionActive = useRef(false);

    useEffect(() => {
        selectionActive.current = !!selectionMode || selected.size > 0;
    }, [selectionMode, selected.size]);

    const cancelTouchHold = useCallback(() => {
        if (!touchHold.current) return;
        window.clearTimeout(touchHold.current.timer);
        touchHold.current = null;
    }, []);

    const clearSelection = useCallback(() => {
        setSelected(new Set());
        setSelectionMode(null);
    }, []);

    const openPrimary = useCallback(
        (item: DriveItem) => {
            if (isTrash) return;
            setSelected(new Set());
            setSelectionMode(null);
            onOpen(item);
        },
        [isTrash, onOpen],
    );

    const enterManualSelection = useCallback(() => {
        setSelectionMode("manual");
        setSelected(new Set());
        requestAnimationFrame(() =>
            doneSelectingButton.current?.focus({ preventScroll: true }),
        );
    }, []);

    const exitSelection = useCallback(() => {
        setSelected(new Set());
        setSelectionMode(null);
        requestAnimationFrame(() =>
            selectButton.current?.focus({ preventScroll: true }),
        );
    }, []);

    useEffect(() => {
        setSelected(new Set());
        setSelectedRecords(new Map());
        setSelectionMode(null);
    }, [selectionKey, selectionReset]);

    useEffect(() => cancelTouchHold, [listingKey, cancelTouchHold]);

    useEffect(() => {
        const escape = (event: KeyboardEvent) => {
            if (
                event.defaultPrevented ||
                event.key !== "Escape" ||
                document.querySelector("dialog[open]") ||
                document.querySelector(".item-actions[open]") ||
                (event.target as HTMLElement).closest(
                    "input:not([type=checkbox]),textarea,[role=menu]",
                )
            )
                return;
            if (!selectionActive.current) return;
            event.preventDefault();
            const row =
                (event.target as HTMLElement).closest<HTMLElement>(
                    ".file-row",
                ) || document.querySelector<HTMLElement>(".file-row.selected");
            const item =
                row?.querySelector<HTMLButtonElement>(".item-name-button");
            setSelected(new Set());
            setSelectionMode(null);
            // Selection checkboxes disappear on Escape. Return keyboard focus to a
            // surviving control instead of letting the browser focus the whole scroller.
            requestAnimationFrame(() => {
                const target = item?.isConnected ? item : selectButton.current;
                target?.focus({ preventScroll: true });
            });
        };
        document.addEventListener("keydown", escape);
        return () => document.removeEventListener("keydown", escape);
    }, []);

    const records = useRef(selectedRecords);
    records.current = selectedRecords;
    useEffect(() => {
        if (!removed) return;
        setSelected((current) =>
            withoutRemoved(current, records.current, removed),
        );
    }, [removed]);

    useEffect(() => {
        if (keepsSelection && !rowsComplete) return;
        // Retain browsing state on refresh, dropping only selections that disappeared.
        const ids = new Set(allItems.map((item) => item.id));
        setSelected((current) => {
            const next = new Set([...current].filter((id) => ids.has(id)));
            return next.size === current.size ? current : next;
        });
    }, [allItems, keepsSelection, rowsComplete]);

    useEffect(() => {
        setSelectedRecords((previous) => {
            const next = new Map<string, DriveItem>();
            for (const id of selected) {
                const record = previous.get(id);
                if (record) next.set(id, record);
            }
            for (const row of allItems)
                if (selected.has(row.id)) next.set(row.id, row);
            return next.size === previous.size &&
                [...next].every(([id, row]) => previous.get(id) === row)
                ? previous
                : next;
        });
    }, [allItems, selected]);

    const selectedIds = useMemo(() => [...selected], [selected]);
    const visibleIds = visibleItems.map((item) => item.id);
    const { api: selection } = usePrimitive(fileSelection, {
        value: selectedIds,
        order: visibleIds,
        onValueChange: (ids, details) => {
            const event = details.event;
            const acrossPages =
                keepsSelection && event && "shiftKey" in event && event.shiftKey
                    ? selectedIds.filter((id) => !visibleIds.includes(id))
                    : [];
            setSelected(new Set([...acrossPages, ...ids]));
        },
    });

    useEffect(() => {
        selection.setAnchor(null);
    }, [selection, listingKey, page, filter, sort, order, resultOffset]);

    const chosen = useMemo(() => {
        const result = allItems.filter((item) => selected.has(item.id));
        if (keepsSelection) {
            const loadedIds = new Set(result.map((item) => item.id));
            for (const id of selected) {
                const record = selectedRecords.get(id);
                if (!loadedIds.has(id) && record) result.push(record);
            }
        }
        return result;
    }, [allItems, keepsSelection, selected, selectedRecords]);

    const toggleItem = useCallback(
        (id: string) => {
            selection.toggle(id, { reason: "item-press" });
        },
        [selection],
    );

    /** Space on a row: like Ctrl-click. */
    const pressItem = useCallback(
        (item: DriveItem) => {
            toggleItem(item.id);
            setSelectionMode((mode) => mode ?? "shortcut");
        },
        [toggleItem],
    );

    /** Shift with an arrow key: like Shift-click. */
    const extendSelection = useCallback(
        (from: DriveItem, to: DriveItem, event: Event) => {
            const anchor = selection.anchor();
            if (!anchor || !visibleIds.includes(anchor))
                selection.setAnchor(from.id);
            selection.extend(to.id, { reason: "item-press", event });
            setSelectionMode((mode) => mode ?? "shortcut");
        },
        [selection, visibleIds],
    );

    const selectItems = useCallback((items: readonly DriveItem[]) => {
        setSelected(new Set(items.map((item) => item.id)));
        setSelectedRecords(new Map(items.map((item) => [item.id, item])));
        setSelectionMode((mode) => mode ?? "shortcut");
    }, []);

    const chooseItem = useCallback(
        (id: string) => {
            selection.choose(id, { reason: "item-press" });
        },
        [selection],
    );

    const clickItem = useCallback(
        (event: ReactMouseEvent<HTMLElement>, item: DriveItem) => {
            if ((event.target as Element).closest(ROW_CONTROL)) return;
            const mouse = pointerKind.current === "mouse" && event.detail > 0;
            const toggleKey = event.ctrlKey || event.metaKey;
            if (
                mouse &&
                event.detail > 1 &&
                selectionMode !== "manual" &&
                !event.shiftKey &&
                !toggleKey
            )
                return;

            if (mouse) {
                event.currentTarget
                    .querySelector<HTMLButtonElement>(".item-name-button")
                    ?.focus({ preventScroll: true });
            }

            const details = {
                reason: "item-press" as const,
                event: event.nativeEvent,
            };
            if (!isPublic && mouse && (event.shiftKey || toggleKey)) {
                event.preventDefault();
                const anchor = selection.anchor();
                if (anchor && !visibleIds.includes(anchor))
                    selection.setAnchor(null);
                if (event.shiftKey)
                    selection.extend(item.id, {
                        ...details,
                        additive: toggleKey,
                    });
                else selection.toggle(item.id, details);
                if (selectionMode !== "manual") setSelectionMode("shortcut");
            } else if (!isPublic && selectionMode === "manual") {
                selection.toggle(item.id, details);
            } else if (mouse) {
                if (!isPublic) {
                    selection.choose(item.id, details);
                    setSelectionMode(null);
                }
            } else {
                openPrimary(item);
            }
        },
        [isPublic, selectionMode, selection, visibleIds, openPrimary],
    );

    const rowPointerHandlers = {
        onPointerDownCapture: (event: ReactPointerEvent<HTMLDivElement>) => {
            cancelTouchHold();
            pointerKind.current = event.pointerType;
            if (!event.isPrimary) return;
            suppressHoldClick.current = false;
            if (isPublic || selectionMode || event.pointerType !== "touch")
                return;
            const target = event.target as Element;
            if (target.closest(ROW_CONTROL)) return;
            const row = target.closest<HTMLElement>(".file-row");
            const itemId = row?.dataset.itemId;
            if (!row || !itemId) return;
            touchHold.current = {
                id: event.pointerId,
                x: event.clientX,
                y: event.clientY,
                timer: window.setTimeout(() => {
                    if (!row.isConnected) return;
                    suppressHoldClick.current = true;
                    onTouchHoldStart?.();
                    setSelected(new Set([itemId]));
                    setSelectionMode("manual");
                }, TOUCH_HOLD_MS),
            };
        },
        onPointerMoveCapture: (event: ReactPointerEvent<HTMLDivElement>) => {
            const hold = touchHold.current;
            if (hold?.id !== event.pointerId) return;
            if (
                Math.hypot(event.clientX - hold.x, event.clientY - hold.y) >
                TOUCH_MOVE_PX
            )
                cancelTouchHold();
        },
        onPointerCancelCapture: cancelTouchHold,
        onPointerUpCapture: cancelTouchHold,
        onContextMenuCapture: (event: ReactMouseEvent<HTMLDivElement>) => {
            if (touchHold.current || suppressHoldClick.current)
                event.preventDefault();
        },
        onClickCapture: (event: ReactMouseEvent<HTMLDivElement>) => {
            if (!suppressHoldClick.current || event.detail === 0) return;
            suppressHoldClick.current = false;
            event.preventDefault();
            event.stopPropagation();
        },
    };

    return {
        selected,
        selectionMode,
        chosen,
        pointerKind,
        selectButton,
        doneSelectingButton,
        setSelected,
        setSelectionMode,
        clearSelection,
        enterManualSelection,
        exitSelection,
        cancelTouchHold,
        toggleItem,
        pressItem,
        extendSelection,
        selectItems,
        chooseItem,
        openPrimary,
        clickItem,
        rowPointerHandlers,
    };
}

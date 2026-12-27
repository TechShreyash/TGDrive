import { useCallback, useEffect } from "react";
import type { DriveItem } from "../../shared/types";

interface ContextAnchor {
    invoker: HTMLElement;
    pointer?: { x: number; y: number };
    originalBounds: DOMRect;
}

const contextAnchors = new WeakMap<HTMLDetailsElement, ContextAnchor>();
const menuContents = new WeakMap<HTMLDetailsElement, () => void>();

/**
 * A row adds its menu's buttons when the menu first opens. `draw` must add them
 * at once: the menu is measured and its first button focused right after.
 */
export function registerItemMenu(
    details: HTMLDetailsElement,
    draw: () => void,
) {
    menuContents.set(details, draw);
}

export function itemMenuInvoker(details: HTMLDetailsElement) {
    return (
        contextAnchors.get(details)?.invoker ?? details.querySelector("summary")
    );
}

export function positionItemMenu(details: HTMLDetailsElement) {
    const panel = details.querySelector<HTMLElement>(".action-menu");
    if (!panel || !panel.showPopover) return;
    if (!details.open) {
        contextAnchors.delete(details);
        if (panel.matches(":popover-open")) panel.hidePopover();
        return;
    }
    const bounds = itemMenuInvoker(details)?.getBoundingClientRect();
    if (!bounds) return;
    menuContents.get(details)?.();
    const context = contextAnchors.get(details);
    panel.style.maxHeight = Math.max(0, window.innerHeight - 24) + "px";
    if (!panel.matches(":popover-open")) panel.showPopover();
    const menu = panel.getBoundingClientRect();
    const left =
        context?.pointer?.x ??
        (context ? bounds.left : bounds.right - menu.width);
    const bottom = context?.pointer?.y ?? bounds.bottom;
    const top = context?.pointer?.y ?? bounds.top;
    const roomBelow = window.innerHeight - bottom - 18;
    panel.style.left =
        Math.max(12, Math.min(left, window.innerWidth - menu.width - 12)) +
        "px";
    panel.style.top =
        Math.max(
            12,
            roomBelow >= menu.height ? bottom + 6 : top - menu.height - 6,
        ) + "px";
}

export function hideItemMenus() {
    document
        .querySelectorAll<HTMLDetailsElement>(".item-actions[open]")
        .forEach((menu) => {
            menu.open = false;
            positionItemMenu(menu);
        });
}

export function useItemContextMenu({
    isPublic,
    selectionMode,
    chooseItem,
    onScroll,
}: {
    isPublic: boolean;
    selectionMode: "manual" | "shortcut" | null;
    chooseItem: (id: string) => void;
    onScroll?: () => void;
}) {
    const closeItemMenus = useCallback(() => {
        const details =
            document.activeElement?.closest<HTMLDetailsElement>(
                ".item-actions",
            );
        const invoker = details && itemMenuInvoker(details);
        hideItemMenus();
        invoker?.focus({ preventScroll: true });
    }, []);

    const openContextMenu = useCallback(
        (
            row: HTMLElement,
            item: DriveItem,
            pointer?: { x: number; y: number },
        ) => {
            const details =
                row.querySelector<HTMLDetailsElement>(".item-actions");
            const invoker = row.querySelector<HTMLElement>(".item-name-button");
            if (!details || !invoker) return false;
            hideItemMenus();
            contextAnchors.set(details, {
                invoker,
                pointer,
                originalBounds: invoker.getBoundingClientRect(),
            });
            if (!isPublic && !selectionMode) chooseItem(item.id);
            details.open = true;
            positionItemMenu(details);
            details
                .querySelector<HTMLElement>(
                    ".action-menu :is(button, a):not([disabled])",
                )
                ?.focus({ preventScroll: true });
            return true;
        },
        [isPublic, selectionMode, chooseItem],
    );

    useEffect(() => {
        const escape = (event: KeyboardEvent) => {
            if (
                event.key !== "Escape" ||
                document.querySelector("dialog[open]") ||
                (event.target as HTMLElement).closest(
                    "input:not([type=checkbox]),textarea,[role=menu]",
                )
            )
                return;
            const openMenu = document.querySelector<HTMLDetailsElement>(
                ".item-actions[open]",
            );
            if (!openMenu) return;
            event.preventDefault();
            const invoker = itemMenuInvoker(openMenu);
            hideItemMenus();
            invoker?.focus({ preventScroll: true });
        };
        const close = (event: MouseEvent) => {
            if (!(event.target as Element).closest(".item-actions"))
                hideItemMenus();
        };
        const reposition = (event: Event) => {
            onScroll?.();
            if ((event.target as Element)?.closest?.(".action-menu")) return;
            document
                .querySelectorAll<HTMLDetailsElement>(".item-actions[open]")
                .forEach((details) => {
                    const context = contextAnchors.get(details);
                    const bounds =
                        itemMenuInvoker(details)?.getBoundingClientRect();
                    const list = details
                        .closest(".file-list-scroll")
                        ?.getBoundingClientRect();
                    if (
                        !bounds ||
                        (context?.pointer &&
                            (bounds.top !== context.originalBounds.top ||
                                bounds.left !== context.originalBounds.left)) ||
                        bounds.bottom <= Math.max(0, list?.top ?? 0) ||
                        bounds.top >=
                            Math.min(
                                window.innerHeight,
                                list?.bottom ?? window.innerHeight,
                            )
                    ) {
                        details.open = false;
                    }
                    positionItemMenu(details);
                });
        };
        document.addEventListener("keydown", escape);
        document.addEventListener("click", close);
        window.addEventListener("resize", hideItemMenus);
        window.addEventListener("scroll", reposition, true);
        return () => {
            document.removeEventListener("keydown", escape);
            document.removeEventListener("click", close);
            window.removeEventListener("resize", hideItemMenus);
            window.removeEventListener("scroll", reposition, true);
            hideItemMenus();
        };
    }, [onScroll]);

    return { closeItemMenus, openContextMenu };
}

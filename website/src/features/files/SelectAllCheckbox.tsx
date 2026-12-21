import type { DriveItem } from "../../shared/types";

export function pageSelectionState(
    visibleItems: readonly DriveItem[],
    selected: ReadonlySet<string>,
) {
    let count = 0;
    for (const item of visibleItems) {
        if (selected.has(item.id)) count += 1;
    }
    return {
        allSelected: visibleItems.length > 0 && count === visibleItems.length,
        indeterminate: count > 0 && count < visibleItems.length,
    };
}

export function togglePageSelection(
    visibleItems: readonly DriveItem[],
    selected: ReadonlySet<string>,
    checked: boolean,
) {
    const next = new Set(selected);
    for (const item of visibleItems) {
        if (checked) next.add(item.id);
        else next.delete(item.id);
    }
    return next;
}

export default function SelectAllCheckbox({
    visibleItems,
    selected,
    onChange,
    className,
}: {
    visibleItems: DriveItem[];
    selected: Set<string>;
    onChange: (next: Set<string>) => void;
    className?: string;
}) {
    const { allSelected, indeterminate } = pageSelectionState(
        visibleItems,
        selected,
    );

    return (
        <label
            className={
                className
                    ? className + " file-checkbox-target"
                    : "file-checkbox-target"
            }
        >
            <input
                type="checkbox"
                aria-label="Select All Files on This Page"
                checked={allSelected}
                ref={(input) => {
                    if (input) input.indeterminate = indeterminate;
                }}
                onChange={(event) => {
                    onChange(
                        togglePageSelection(
                            visibleItems,
                            selected,
                            event.target.checked,
                        ),
                    );
                }}
            />
        </label>
    );
}

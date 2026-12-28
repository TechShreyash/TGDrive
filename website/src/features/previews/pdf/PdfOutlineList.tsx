import { useState, type KeyboardEvent } from "react";
import { ChevronRight } from "lucide-react";
import type { OutlineEntry, PdfOutline } from "./pdfOutline";

/** Arrow keys walk through the entries, besides Tab. */
function walk(event: KeyboardEvent<HTMLElement>) {
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
    if (!step) return;
    const entries = [
        ...event.currentTarget.querySelectorAll<HTMLElement>(
            ".pdf-outline-entry",
        ),
    ];
    const row = (event.target as HTMLElement).closest(".pdf-outline-row");
    const at = entries.findIndex((entry) => row?.contains(entry));
    event.preventDefault();
    entries[at < 0 ? 0 : at + step]?.focus();
}

function Entries({
    entries,
    depth,
    open,
    toggle,
    onOpen,
}: {
    entries: OutlineEntry[];
    depth: number;
    open: Set<number>;
    toggle: (id: number) => void;
    onOpen: (entry: OutlineEntry) => void;
}) {
    return (
        <ul>
            {entries.map((entry) => {
                const expanded = open.has(entry.id);
                const nested = entry.children.length > 0;
                return (
                    <li key={entry.id}>
                        <div
                            className="pdf-outline-row"
                            // Deep levels stop moving, so titles keep their room.
                            style={{
                                paddingInlineStart: Math.min(depth, 6) * 14,
                            }}
                        >
                            {nested ? (
                                <button
                                    type="button"
                                    className="pdf-outline-toggle"
                                    aria-expanded={expanded}
                                    aria-label={"Sections of " + entry.title}
                                    onClick={() => toggle(entry.id)}
                                >
                                    <ChevronRight
                                        size={16}
                                        aria-hidden="true"
                                    />
                                </button>
                            ) : (
                                <span className="pdf-outline-toggle" />
                            )}
                            <button
                                type="button"
                                className="pdf-outline-entry"
                                onClick={() =>
                                    entry.destination
                                        ? onOpen(entry)
                                        : toggle(entry.id)
                                }
                            >
                                {entry.title}
                            </button>
                        </div>
                        {nested && expanded && (
                            <Entries
                                entries={entry.children}
                                depth={depth + 1}
                                open={open}
                                toggle={toggle}
                                onOpen={onOpen}
                            />
                        )}
                    </li>
                );
            })}
        </ul>
    );
}

export default function PdfOutlineList({
    outline,
    problem,
    onOpen,
}: {
    outline: PdfOutline;
    problem: string;
    onOpen: (entry: OutlineEntry) => void;
}) {
    const [open, setOpen] = useState<Set<number>>(
        // One entry at the top is usually the title of the document.
        () =>
            new Set(
                outline.entries.length === 1 ? [outline.entries[0]!.id] : [],
            ),
    );
    function toggle(id: number) {
        setOpen((old) => {
            const next = new Set(old);
            if (!next.delete(id)) next.add(id);
            return next;
        });
    }
    return (
        <nav aria-label="Outline" onKeyDown={walk}>
            {problem && <p role="alert">{problem}</p>}
            <Entries
                entries={outline.entries}
                depth={0}
                open={open}
                toggle={toggle}
                onOpen={onOpen}
            />
            {outline.shortened && (
                <p>This outline is long. Only its first entries are listed.</p>
            )}
        </nav>
    );
}

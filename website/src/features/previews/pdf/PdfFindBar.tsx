import { useEffect, useRef, useState, type RefObject } from "react";
import { ChevronDown, ChevronUp, X } from "lucide-react";
import { Input } from "@ui-sdk/react/input";
import { MAX_QUERY_CHARACTERS, type PdfSearchState } from "./pdfSearch";

const TYPING_PAUSE_MS = 250;

export function searchSummary(state: PdfSearchState): string {
    const { needle, searching, total, ordinal, capped, hasText } = state;
    if (!needle) return "";
    if (searching)
        return total ? `${total.toLocaleString()} found…` : "Searching…";
    if (total)
        return `${ordinal.toLocaleString()} of ${total.toLocaleString()}${capped ? "+" : ""}`;
    return hasText ? "No matches" : "No text to search";
}

/** Long answers that do not fit beside the field. */
function searchNote({
    needle,
    searching,
    total,
    hasText,
    unreadable,
}: PdfSearchState) {
    if (!needle || searching) return "";
    if (unreadable)
        return `The text of ${unreadable === 1 ? "1 page" : unreadable.toLocaleString() + " pages"} could not be read.`;
    return total || hasText
        ? ""
        : "This PDF has pictures of its pages, without text.";
}

export default function PdfFindBar({
    input,
    initial,
    state,
    onSearch,
    onMove,
    onClose,
}: {
    input: RefObject<HTMLInputElement | null>;
    /** The last query, offered again. */
    initial: string;
    state: PdfSearchState;
    onSearch: (query: string) => void;
    onMove: (step: 1 | -1) => void;
    onClose: () => void;
}) {
    const [query, setQuery] = useState(initial);
    const sent = useRef<string | null>(null);
    const search = useRef(onSearch);
    search.current = onSearch;
    function send(value: string) {
        if (sent.current === value) return false;
        sent.current = value;
        search.current(value);
        return true;
    }
    useEffect(() => {
        const timer = setTimeout(
            () => send(query),
            sent.current === null ? 0 : TYPING_PAUSE_MS,
        );
        return () => clearTimeout(timer);
    }, [query]);
    useEffect(() => {
        input.current?.focus();
        input.current?.select();
    }, [input]);
    const summary = searchSummary(state);
    const note = searchNote(state);
    return (
        <div className="pdf-find" role="search" aria-label="Find in PDF">
            <Input
                ref={input}
                className="pdf-find-query"
                type="text"
                aria-label="Find in PDF"
                placeholder="Find in PDF"
                autoComplete="off"
                autoCapitalize="none"
                spellCheck={false}
                enterKeyHint="search"
                maxLength={MAX_QUERY_CHARACTERS}
                value={query}
                onValueChange={(value) => setQuery(value)}
                onKeyDown={(event) => {
                    if (event.key !== "Enter" || event.nativeEvent.isComposing)
                        return;
                    event.preventDefault();
                    if (!send(query)) onMove(event.shiftKey ? -1 : 1);
                }}
            />
            <span className="pdf-find-count" aria-hidden="true">
                {summary}
            </span>
            {/* Counting is not read out, only its result. */}
            <span className="sr-only" role="status">
                {state.searching ? "" : [summary, note].join(" ").trim()}
            </span>
            <button
                type="button"
                className="icon-button"
                aria-label="Previous match"
                title="Previous match (Shift+Enter)"
                disabled={!state.current}
                onClick={() => onMove(-1)}
            >
                <ChevronUp size={18} aria-hidden="true" />
            </button>
            <button
                type="button"
                className="icon-button"
                aria-label="Next match"
                title="Next match (Enter)"
                disabled={!state.current}
                onClick={() => onMove(1)}
            >
                <ChevronDown size={18} aria-hidden="true" />
            </button>
            <button
                type="button"
                className="icon-button"
                aria-label="Close search"
                title="Close search (Escape)"
                onClick={onClose}
            >
                <X size={18} aria-hidden="true" />
            </button>
            {note && (
                <p className="pdf-find-note" aria-hidden="true">
                    {note}
                </p>
            )}
        </div>
    );
}

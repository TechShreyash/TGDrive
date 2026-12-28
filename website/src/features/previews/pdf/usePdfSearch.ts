import {
    useCallback,
    useEffect,
    useRef,
    useState,
    type RefObject,
} from "react";
import type { PDFDocumentProxy } from "pdfjs-dist";
import { readPageText } from "./pdfPageText";
import { NO_SEARCH, PdfSearch } from "./pdfSearch";

/** Text is read only while the search is open and has a query. */
export function usePdfSearch(
    document: PDFDocumentProxy | null,
    reader: RefObject<HTMLElement | null>,
    currentPage: RefObject<number>,
    isShown: (page: number) => boolean,
    menuOpen: boolean,
) {
    const [open, setOpen] = useState(false);
    const [state, setState] = useState(NO_SEARCH);
    const input = useRef<HTMLInputElement | null>(null);
    const query = useRef("");
    const search = useRef<PdfSearch | null>(null);
    useEffect(() => {
        setOpen(false);
        setState(NO_SEARCH);
        if (!document) return;
        const next = new PdfSearch(
            document.numPages,
            (page, signal) => readPageText(document, page, signal, isShown),
            setState,
        );
        search.current = next;
        return () => {
            search.current = null;
            next.close();
        };
    }, [document, isShown]);

    const show = useCallback(() => {
        setOpen(true);
        input.current?.focus();
        input.current?.select();
    }, []);
    const close = useCallback(() => {
        setOpen(false);
        search.current?.clear();
        reader.current?.focus({ preventScroll: true });
    }, [reader]);
    useEffect(() => {
        if (!document) return;
        const keydown = (event: KeyboardEvent) => {
            if (event.defaultPrevented || event.isComposing) return;
            // Another dialog above the reader keeps its own keys.
            const viewer = reader.current?.closest("dialog");
            const target = event.target as Node | null;
            if (
                viewer &&
                target !== viewer.ownerDocument.body &&
                !viewer.contains(target)
            )
                return;
            if (event.key === "Escape") {
                // Only the search closes, not the whole preview.
                if (!open || menuOpen) return;
                event.preventDefault();
                close();
            } else if (
                event.key.toLowerCase() === "f" &&
                (event.ctrlKey || event.metaKey) &&
                !event.altKey &&
                !event.shiftKey
            ) {
                event.preventDefault();
                show();
            }
        };
        window.addEventListener("keydown", keydown);
        return () => window.removeEventListener("keydown", keydown);
    }, [document, reader, show, close, open, menuOpen]);

    return {
        open,
        show,
        state,
        input,
        lastQuery: query,
        find: useCallback(
            (value: string) => {
                query.current = value;
                search.current?.start(value, currentPage.current);
            },
            [currentPage],
        ),
        move: useCallback((step: 1 | -1) => search.current?.move(step), []),
        close,
    };
}

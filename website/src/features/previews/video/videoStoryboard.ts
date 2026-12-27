import type { MoviElement } from "movi-player/element/slim";
import { readBoundedResponse } from "../previewIO";
import { pinnedMoviElement } from "./moviPlayerContracts";

/** One stored JPEG with small pictures from the whole video, and its layout. */
export type Storyboard = {
    sheet: Blob;
    columns: number;
    rows: number;
    count: number;
    /** Each picture stands for this many seconds. */
    interval: number;
    width: number;
    height: number;
};

const MAX_SHEET_BYTES = 1024 * 1024;

export function videoStoryboardUrl(path: string, auth: string): string {
    return (
        "/api/v1/storyboard?" +
        new URLSearchParams({ path, ...(auth ? { auth } : {}) })
    );
}

function layoutFrom(headers: Headers): Omit<Storyboard, "sheet"> | null {
    const value = (name: string) => Number(headers.get("X-Storyboard-" + name));
    const layout = {
        columns: value("Cols"),
        rows: value("Rows"),
        count: value("Count"),
        interval: value("Interval-Sec"),
        width: value("Tile-W"),
        height: value("Tile-H"),
    };
    const { interval, ...cells } = layout;
    return Object.values(cells).every(
        (cell) => Number.isSafeInteger(cell) && cell > 0,
    ) &&
        layout.count <= layout.columns * layout.rows &&
        Number.isFinite(interval) &&
        interval > 0
        ? layout
        : null;
}

/** The stored sheet, or null: without one there are simply no pictures. */
export async function loadStoryboard(
    url: string,
    signal: AbortSignal,
): Promise<Storyboard | null> {
    try {
        const response = await fetch(url, {
            credentials: "same-origin",
            cache: "no-cache",
            headers: { Accept: "image/jpeg" },
            signal,
        });
        const layout = layoutFrom(response.headers);
        if (
            response.status !== 200 ||
            !layout ||
            !response.headers.get("Content-Type")?.startsWith("image/jpeg")
        ) {
            await response.body?.cancel();
            return null;
        }
        const bytes = await readBoundedResponse(
            response,
            MAX_SHEET_BYTES,
            signal,
        );
        return {
            ...layout,
            sheet: new Blob([bytes.slice()], { type: "image/jpeg" }),
        };
    } catch {
        return null;
    }
}

/** Where a sheet has to sit so that a 16:10 box shows the picture for `time`. */
export function storyboardBackground(
    storyboard: Omit<Storyboard, "sheet">,
    time: number,
): { size: string; position: string } {
    const { columns, rows, count, interval } = storyboard;
    const index = Math.min(
        count - 1,
        Math.max(0, Math.floor(time / interval) || 0),
    );
    const percent = (cell: number, cells: number) =>
        cells > 1 ? (cell / (cells - 1)) * 100 : 0;
    return {
        size: `${columns * 100}% ${rows * 100}%`,
        position:
            `${percent(index % columns, columns)}% ` +
            `${percent(Math.floor(index / columns), rows)}%`,
    };
}

/** A picture from inside the chapter: tiles show the middle of their interval. */
export function chapterPictureTime(
    start: number,
    end: number,
    interval: number,
): number {
    return Math.min(
        start + interval / 2,
        end > start ? (start + end) / 2 : Infinity,
    );
}

/**
 * Shows the stored sheet on the seek bar and on chapter cards. It is requested
 * once, when playback starts or when the viewer first asks for a picture.
 */
export function attachVideoStoryboard(
    element: MoviElement,
    url: string,
): () => void {
    const player = pinnedMoviElement(element);
    const shadow = player.shadowRoot;
    const panel = shadow?.querySelector<HTMLElement>(".movi-timeline-panel");
    const strip = shadow?.querySelector<HTMLElement>(".movi-timeline-strip");
    const progress = shadow?.querySelector<HTMLElement>(".movi-progress-bar");
    if (!panel || !strip) return () => {};
    const closing = new AbortController();
    const { signal } = closing;
    let requested = false;
    let storyboard: Storyboard | null = null;
    let sheetUrl: string | undefined;
    let pointer: { clientX: number; clientY: number } | null = null;

    const paintChapters = () => {
        if (!storyboard) return;
        for (const card of strip.querySelectorAll<HTMLElement>(
            ".movi-timeline-chapter",
        )) {
            if (card.querySelector(".tgdrive-chapter-picture")) continue;
            const { size, position } = storyboardBackground(
                storyboard,
                chapterPictureTime(
                    Number(card.dataset.start),
                    Number(card.dataset.end),
                    storyboard.interval,
                ),
            );
            const picture = card.ownerDocument.createElement("div");
            picture.className = "tgdrive-chapter-picture";
            picture.style.backgroundImage = `url("${sheetUrl}")`;
            picture.style.backgroundSize = size;
            picture.style.backgroundPosition = position;
            card.prepend(picture);
        }
    };
    const show = async (loaded: Storyboard) => {
        const address = URL.createObjectURL(loaded.sheet);
        const release = () => URL.revokeObjectURL(address);
        signal.addEventListener("abort", release, { once: true });
        // The player paints a tile only once its own copy is decoded.
        const image = player.warmSheet(address);
        await image?.decode();
        const { columns, rows, interval, width, height } = loaded;
        if (
            signal.aborted ||
            image?.naturalWidth !== columns * width ||
            image.naturalHeight !== rows * height
        )
            return release();
        storyboard = loaded;
        sheetUrl = address;
        player.storyboard = {
            columns,
            rows,
            width,
            height,
            fragments: [{ url: address, duration: columns * rows * interval }],
        };
        paintChapters();
        // A pointer that rests on the seek bar gets its picture as well.
        if (pointer)
            progress?.dispatchEvent(new MouseEvent("mousemove", pointer));
    };
    const request = () => {
        if (requested || signal.aborted) return;
        requested = true;
        void loadStoryboard(url, signal)
            .then((loaded) => (loaded ? show(loaded) : undefined))
            .catch(() => {});
    };
    const observer = new MutationObserver(() => {
        if (player.isTimelineOpen()) request();
        paintChapters();
    });
    observer.observe(panel, { attributes: true, attributeFilter: ["style"] });
    observer.observe(strip, { childList: true });
    player.addEventListener("playing", request, { signal });
    for (const type of ["pointerenter", "pointerdown"])
        progress?.addEventListener(type, request, { signal });
    progress?.addEventListener(
        "mousemove",
        ({ clientX, clientY }) => (pointer = { clientX, clientY }),
        { signal },
    );
    progress?.addEventListener("pointerleave", () => (pointer = null), {
        signal,
    });
    return () => {
        closing.abort();
        observer.disconnect();
    };
}

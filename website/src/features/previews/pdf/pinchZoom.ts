export type Point = { x: number; y: number };

/** Smaller changes come from two fingers that only move the page. */
const SMALLEST_CHANGE = 0.02;

function between(touches: TouchList): { center: Point; distance: number } {
    const [first, second] = [touches[0]!, touches[1]!];
    return {
        center: {
            x: (first.clientX + second.clientX) / 2,
            y: (first.clientY + second.clientY) / 2,
        },
        distance: Math.hypot(
            first.clientX - second.clientX,
            first.clientY - second.clientY,
        ),
    };
}

/**
 * Follow a pinch with two fingers. The content is only stretched while the
 * fingers move, and drawn again once when they leave.
 */
export function followPinch(
    area: HTMLElement,
    content: HTMLElement,
    {
        begin,
        zoom,
    }: {
        /** The smallest and largest change allowed now, or null for none. */
        begin: (center: Point) => { least: number; most: number } | null;
        zoom: (change: number, center: Point) => void;
    },
): () => void {
    let pinch: {
        start: ReturnType<typeof between>;
        least: number;
        most: number;
        change: number;
        center: Point;
    } | null = null;
    let frame = 0;

    const touchstart = (event: TouchEvent) => {
        if (event.touches.length !== 2) {
            end();
            return;
        }
        const start = between(event.touches);
        const allowed = start.distance > 0 ? begin(start.center) : null;
        if (!allowed) return;
        const box = content.getBoundingClientRect();
        content.style.transformOrigin = `${start.center.x - box.left}px ${start.center.y - box.top}px`;
        pinch = { start, ...allowed, change: 1, center: start.center };
    };
    const touchmove = (event: TouchEvent) => {
        // The browser is already scrolling when it cannot be stopped.
        if (!pinch || event.touches.length !== 2 || !event.cancelable) return;
        event.preventDefault();
        const { center, distance } = between(event.touches);
        pinch.center = center;
        pinch.change = Math.min(
            pinch.most,
            Math.max(pinch.least, distance / pinch.start.distance),
        );
        cancelAnimationFrame(frame);
        frame = requestAnimationFrame(() => {
            if (!pinch) return;
            const x = pinch.center.x - pinch.start.center.x;
            const y = pinch.center.y - pinch.start.center.y;
            content.style.transform = `translate(${x}px, ${y}px) scale(${pinch.change})`;
        });
    };
    function reset() {
        cancelAnimationFrame(frame);
        content.style.transform = "";
        content.style.transformOrigin = "";
    }
    function end() {
        if (!pinch) return;
        const { start, change, center } = pinch;
        pinch = null;
        reset();
        if (Math.abs(change - 1) >= SMALLEST_CHANGE) zoom(change, center);
        else
            area.scrollBy({
                left: start.center.x - center.x,
                top: start.center.y - center.y,
                behavior: "instant",
            });
    }
    area.addEventListener("touchstart", touchstart, { passive: true });
    area.addEventListener("touchmove", touchmove, { passive: false });
    area.addEventListener("touchend", end);
    area.addEventListener("touchcancel", end);
    return () => {
        pinch = null;
        reset();
        area.removeEventListener("touchstart", touchstart);
        area.removeEventListener("touchmove", touchmove);
        area.removeEventListener("touchend", end);
        area.removeEventListener("touchcancel", end);
    };
}

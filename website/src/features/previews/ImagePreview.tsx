import {
    useCallback,
    useEffect,
    useRef,
    useState,
    type PointerEvent,
    type SyntheticEvent,
} from "react";
import { createPortal } from "react-dom";
import { Minus, Plus, Scan } from "lucide-react";
import {
    MAX_SCALE,
    closeUpScale,
    fitScale,
    panBy,
    restage,
    stepScale,
    wheelFactor,
    zoomAt,
    type ImageView,
    type Point,
    type Size,
} from "./imageZoom";

const CENTER: Point = { x: 0, y: 0 };
const KEY_PAN = 80;
/** A finger moves a little during a tap. */
const TAP_SLOP = 10;
const DOUBLE_TAP_MS = 300;
const SWIPE_DISTANCE = 60;

/** Whether a key press belongs to a field instead of the viewer. */
export function typesInto(target: EventTarget | null): boolean {
    return (
        target instanceof Element &&
        target.closest("input,textarea,select,[contenteditable=true]") !== null
    );
}

export default function ImagePreview({
    src,
    name,
    placeholder,
    controls,
    onLoad,
    onError,
    onSwipe,
}: {
    src: string;
    name: string;
    /** The stored thumbnail as a CSS image, while the picture is on its way. */
    placeholder?: string;
    /** Where the zoom controls go. */
    controls: HTMLElement | null;
    onLoad: () => void;
    onError: (event: SyntheticEvent<HTMLElement>) => void;
    /** A sideways swipe over a fitted picture. */
    onSwipe: (direction: "previous" | "next") => void;
}) {
    const stage = useRef<HTMLDivElement>(null);
    const [image, setImage] = useState<Size | null>(null);
    const [area, setArea] = useState<Size | null>(null);
    const [view, setView] = useState<ImageView | null>(null);
    // Several pointer events can arrive before the next render.
    const latest = useRef({ image, area, view });
    latest.current.image = image;
    latest.current.area = area;
    const change = useCallback(
        (
            next: (
                view: ImageView | null,
                image: Size,
                area: Size,
            ) => ImageView | null,
        ) => {
            const { image, area, view } = latest.current;
            if (!image || !area) return;
            const value = next(view, image, area);
            latest.current.view = value;
            setView(value);
        },
        [],
    );
    const zoom = useCallback(
        (scale: (current: number) => number, point = CENTER) =>
            change((view, image, area) =>
                zoomAt(
                    view,
                    scale(view?.scale ?? fitScale(image, area)),
                    point,
                    image,
                    area,
                ),
            ),
        [change],
    );
    const toggle = (point: Point) =>
        change((view, image, area) =>
            view
                ? null
                : zoomAt(
                      null,
                      closeUpScale(fitScale(image, area)),
                      point,
                      image,
                      area,
                  ),
        );

    useEffect(() => {
        const node = stage.current!;
        const observer = new ResizeObserver(([entry]) => {
            if (!entry) return;
            const { width, height } = entry.contentRect;
            const next = { width, height };
            latest.current.area = next;
            setArea(next);
            change(restage);
        });
        observer.observe(node);
        // React listens to the wheel passively, and then the page would zoom.
        const wheel = (event: WheelEvent) => {
            event.preventDefault();
            zoom((scale) => scale * wheelFactor(event), pointOn(node, event));
        };
        node.addEventListener("wheel", wheel, { passive: false });
        return () => {
            observer.disconnect();
            node.removeEventListener("wheel", wheel);
        };
    }, [change, zoom]);

    useEffect(() => {
        const keys = (event: KeyboardEvent) => {
            if (
                event.defaultPrevented ||
                event.ctrlKey ||
                event.metaKey ||
                event.altKey ||
                typesInto(event.target)
            )
                return;
            const pan = (x: number, y: number) =>
                change((view, image, area) =>
                    panBy(view, x * KEY_PAN, y * KEY_PAN, image, area),
                );
            if (event.key === "+" || event.key === "=")
                zoom((scale) => stepScale(scale, 1));
            else if (event.key === "-" || event.key === "_")
                zoom((scale) => stepScale(scale, -1));
            else if (event.key === "0") change(() => null);
            // Over a fitted picture the arrows belong to the file list.
            else if (!latest.current.view) return;
            else if (event.key === "ArrowLeft") pan(1, 0);
            else if (event.key === "ArrowRight") pan(-1, 0);
            else if (event.key === "ArrowUp") pan(0, 1);
            else if (event.key === "ArrowDown") pan(0, -1);
            else return;
            event.preventDefault();
        };
        document.addEventListener("keydown", keys, { capture: true });
        return () =>
            document.removeEventListener("keydown", keys, { capture: true });
    }, [change, zoom]);

    const pointers = useRef(new Map<number, Point>());
    const gesture = useRef({ start: CENTER, moved: false, pinched: false });
    const lastTap = useRef<(Point & { at: number }) | null>(null);
    const pointerType = useRef("");
    const pointerDown = (event: PointerEvent<HTMLDivElement>) => {
        if (event.button !== 0) return;
        const node = event.currentTarget;
        const point = pointOn(node, event);
        pointerType.current = event.pointerType;
        node.setPointerCapture(event.pointerId);
        pointers.current.set(event.pointerId, point);
        if (pointers.current.size === 1)
            gesture.current = { start: point, moved: false, pinched: false };
        else gesture.current.pinched = true;
    };
    const pointerMove = (event: PointerEvent<HTMLDivElement>) => {
        const previous = pointers.current.get(event.pointerId);
        if (!previous) return;
        const point = pointOn(event.currentTarget, event);
        const [other] = [...pointers.current]
            .filter(([id]) => id !== event.pointerId)
            .map(([, value]) => value);
        pointers.current.set(event.pointerId, point);
        const { start } = gesture.current;
        gesture.current.moved ||= distance(point, start) > TAP_SLOP;
        if (!other) {
            change((view, image, area) =>
                panBy(
                    view,
                    point.x - previous.x,
                    point.y - previous.y,
                    image,
                    area,
                ),
            );
            return;
        }
        const from = middle(previous, other);
        const to = middle(point, other);
        const spread = distance(point, other) / distance(previous, other);
        if (!Number.isFinite(spread)) return;
        change((view, image, area) =>
            panBy(
                zoomAt(
                    view,
                    (view?.scale ?? fitScale(image, area)) * spread,
                    from,
                    image,
                    area,
                ),
                to.x - from.x,
                to.y - from.y,
                image,
                area,
            ),
        );
    };
    const pointerUp = (event: PointerEvent<HTMLDivElement>) => {
        if (!pointers.current.delete(event.pointerId)) return;
        const { start, moved, pinched } = gesture.current;
        const tapped = lastTap.current;
        lastTap.current = null;
        if (
            pointers.current.size ||
            pinched ||
            event.type === "pointercancel" ||
            event.pointerType === "mouse"
        )
            return;
        const point = pointOn(event.currentTarget, event);
        if (!moved) {
            if (
                tapped &&
                event.timeStamp - tapped.at < DOUBLE_TAP_MS &&
                distance(tapped, point) < TAP_SLOP * 3
            )
                toggle(point);
            else lastTap.current = { ...point, at: event.timeStamp };
            return;
        }
        const x = point.x - start.x;
        if (
            !latest.current.view &&
            Math.abs(x) > SWIPE_DISTANCE &&
            Math.abs(x) > Math.abs(point.y - start.y) * 1.5
        )
            onSwipe(x < 0 ? "next" : "previous");
    };

    const fit = image && area ? fitScale(image, area) : null;
    const scale = view?.scale ?? fit;
    return (
        <>
            <div
                ref={stage}
                className={"image-stage" + (view ? " image-stage-zoomed" : "")}
                onPointerDown={pointerDown}
                onPointerMove={pointerMove}
                onPointerUp={pointerUp}
                onPointerCancel={pointerUp}
                onDoubleClick={(event) => {
                    // Some browsers also report a double tap as a double click.
                    if (pointerType.current === "mouse")
                        toggle(pointOn(event.currentTarget, event));
                }}
            >
                <img
                    src={src}
                    alt={name}
                    draggable={false}
                    data-placeholder={placeholder ? true : undefined}
                    style={{
                        backgroundImage: placeholder,
                        ...(view && image
                            ? {
                                  width: image.width * view.scale,
                                  height: image.height * view.scale,
                                  transform: `translate(-50%, -50%) translate(${view.x}px, ${view.y}px)`,
                              }
                            : null),
                    }}
                    onLoad={(event) => {
                        const picture = event.currentTarget;
                        // An SVG file can be without a size of its own.
                        const size = {
                            width: picture.naturalWidth || picture.offsetWidth,
                            height:
                                picture.naturalHeight || picture.offsetHeight,
                        };
                        // Another quality has another size, so start again.
                        latest.current.image = size;
                        latest.current.view = null;
                        setImage(size);
                        setView(null);
                        onLoad();
                    }}
                    onError={onError}
                />
            </div>
            {controls &&
                createPortal(
                    <div
                        className="image-zoom"
                        role="group"
                        aria-label="Image zoom"
                    >
                        <button
                            type="button"
                            className="icon-button"
                            aria-label="Zoom out"
                            title="Zoom out (-)"
                            aria-disabled={!view}
                            onClick={() =>
                                zoom((current) => stepScale(current, -1))
                            }
                        >
                            <Minus size={18} aria-hidden="true" />
                        </button>
                        <span className="image-zoom-level" aria-live="polite">
                            {scale === null
                                ? ""
                                : Math.max(1, Math.round(scale * 100)) + "%"}
                        </span>
                        <button
                            type="button"
                            className="icon-button"
                            aria-label="Zoom in"
                            title="Zoom in (+)"
                            aria-disabled={scale === null || scale >= MAX_SCALE}
                            onClick={() =>
                                zoom((current) => stepScale(current, 1))
                            }
                        >
                            <Plus size={18} aria-hidden="true" />
                        </button>
                        <button
                            type="button"
                            className="icon-button"
                            aria-label="Fit image"
                            title="Fit image (0)"
                            aria-disabled={!view}
                            onClick={() => change(() => null)}
                        >
                            <Scan size={18} aria-hidden="true" />
                        </button>
                    </div>,
                    controls,
                )}
        </>
    );
}

/** Where a pointer is, counted from the centre of the stage. */
function pointOn(
    node: HTMLElement,
    event: { clientX: number; clientY: number },
): Point {
    const box = node.getBoundingClientRect();
    return {
        x: event.clientX - box.left - box.width / 2,
        y: event.clientY - box.top - box.height / 2,
    };
}

function distance(a: Point, b: Point): number {
    return Math.hypot(a.x - b.x, a.y - b.y);
}

function middle(a: Point, b: Point): Point {
    return { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
}

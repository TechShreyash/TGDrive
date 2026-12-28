/**
 * Zoom arithmetic of the image viewer. A scale of 1 shows one pixel of the
 * picture as one CSS pixel. Points and offsets count from the stage's centre.
 */
export interface Size {
    width: number;
    height: number;
}
export interface Point {
    x: number;
    y: number;
}
/** A picture larger than its fitted size. `null` means it is fitted. */
export interface ImageView extends Point {
    scale: number;
}

export const MAX_SCALE = 8;
const BUTTON_STEP = 1.5;

/** A small picture keeps its own size: enlarging it would only blur it. */
export function fitScale(image: Size, stage: Size): number {
    if (!(image.width > 0 && image.height > 0)) return 1;
    return Math.min(
        1,
        Math.max(1, stage.width) / image.width,
        Math.max(1, stage.height) / image.height,
    );
}

/** Keep an edge of the picture from moving past the same edge of the stage. */
function within(view: ImageView, image: Size, stage: Size): ImageView {
    const limit = (offset: number, picture: number, room: number) => {
        const spare = Math.max(0, (picture * view.scale - room) / 2);
        return Math.min(spare, Math.max(-spare, offset));
    };
    return {
        scale: view.scale,
        x: limit(view.x, image.width, stage.width),
        y: limit(view.y, image.height, stage.height),
    };
}

/** Change the scale while the point under the pointer stays where it is. */
export function zoomAt(
    view: ImageView | null,
    scale: number,
    point: Point,
    image: Size,
    stage: Size,
): ImageView | null {
    const fit = fitScale(image, stage);
    const next = Math.min(MAX_SCALE, scale);
    if (!(next > fit * 1.001)) return null;
    const from = view ?? { scale: fit, x: 0, y: 0 };
    const ratio = next / from.scale;
    return within(
        {
            scale: next,
            x: point.x - (point.x - from.x) * ratio,
            y: point.y - (point.y - from.y) * ratio,
        },
        image,
        stage,
    );
}

export function panBy(
    view: ImageView | null,
    x: number,
    y: number,
    image: Size,
    stage: Size,
): ImageView | null {
    return (
        view && within({ ...view, x: view.x + x, y: view.y + y }, image, stage)
    );
}

/** After the stage changed its size, for example when a phone was turned. */
export function restage(
    view: ImageView | null,
    image: Size,
    stage: Size,
): ImageView | null {
    return view && view.scale > fitScale(image, stage) * 1.001
        ? within(view, image, stage)
        : null;
}

/** The scale one button press away. It stops at the actual size on the way. */
export function stepScale(scale: number, direction: 1 | -1): number {
    const next = direction > 0 ? scale * BUTTON_STEP : scale / BUTTON_STEP;
    const passes = direction > 0 ? scale < 0.999 : scale > 1.001;
    return passes && (direction > 0 ? next > 1 : next < 1) ? 1 : next;
}

/** A double click shows the actual size, or twice a picture that fits at it. */
export function closeUpScale(fit: number): number {
    return Math.max(1, fit * 2);
}

/** Wheels report pixels, lines or pages, and a trackpad pinch adds Ctrl. */
export function wheelFactor(event: {
    deltaY: number;
    deltaMode: number;
    ctrlKey: boolean;
}): number {
    const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? 400 : 1;
    const delta = Math.min(200, Math.max(-200, event.deltaY * unit));
    return Math.exp(-delta * (event.ctrlKey ? 0.01 : 0.002));
}

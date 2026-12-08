import type { MoviElement } from "movi-player/element/slim";
import { attachVideoPresentation } from "./videoPlayerPresentation";
import { installVideoPlayerPip } from "./videoPlayerPip";
import { attachVideoGestures } from "./videoPlayerGestures";
import { attachVideoPreviews } from "./videoPlayerPreviews";

export function createVideoPlaybackAttempt() {
    const controller = new AbortController();
    const cleanups: (() => void)[] = [];
    let disposed = false;
    let player: MoviElement | undefined;
    let poster: string | undefined;
    let frameId: number | undefined;

    return {
        signal: controller.signal,
        get disposed() {
            return disposed;
        },
        get hasPoster() {
            return poster !== undefined;
        },
        attach(element: MoviElement, openDiagnostics: () => void) {
            player = element;
            cleanups.push(attachVideoPresentation(element, openDiagnostics));
            cleanups.push(installVideoPlayerPip(element));
            cleanups.push(attachVideoGestures(element));
            cleanups.push(attachVideoPreviews(element));
        },
        setPoster(blob: Blob) {
            if (!player) return;
            if (poster) URL.revokeObjectURL(poster);
            poster = URL.createObjectURL(blob);
            player.setAttribute("poster", poster);
        },
        listen(
            target: EventTarget,
            type: string,
            listener: EventListener,
            capture = false,
        ) {
            target.addEventListener(type, listener, {
                capture,
                signal: controller.signal,
            });
        },
        observeFrames(observe: (now: number, metadata: unknown) => void) {
            const element = player;
            if (!element) return;
            const next = (now: number, metadata: unknown) => {
                if (disposed) return;
                observe(now, metadata);
                if (!disposed)
                    frameId = element.requestVideoFrameCallback(next);
            };
            frameId = element.requestVideoFrameCallback(next);
        },
        onDispose(cleanup: () => void) {
            cleanups.push(cleanup);
        },
        abortRequests() {
            controller.abort();
        },
        dispose(saveAndRelease: () => void) {
            if (disposed) return;
            disposed = true;
            controller.abort();
            if (frameId !== undefined)
                player?.cancelVideoFrameCallback(frameId);
            try {
                saveAndRelease();
            } finally {
                try {
                    for (const cleanup of cleanups) cleanup();
                } finally {
                    player?.remove();
                    if (poster) URL.revokeObjectURL(poster);
                }
            }
        },
    };
}

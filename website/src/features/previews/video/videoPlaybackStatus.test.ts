import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { MoviPlayerAdapter } from "./MoviPlayerAdapter";

const watchCallbacks = new Map<string, { stop: ReturnType<typeof vi.fn> }>();
const watchFileRequestStatusMock = vi.fn((url: string) => {
    const stop = vi.fn();
    watchCallbacks.set(url, { stop });
    return stop;
});

type HookEffect = {
    deps?: unknown[];
    cleanup?: (() => void) | void;
};
const hookState = {
    states: [] as unknown[],
    refs: [] as { current: unknown }[],
    memos: [] as { value: unknown; deps?: unknown[] }[],
    effects: [] as HookEffect[],
    stateIndex: 0,
    refIndex: 0,
    memoIndex: 0,
    effectIndex: 0,
};

vi.mock("../fileRequestStatus", () => ({
    fileRequestStatusUrl: (
        path: string,
        requestId: string,
        auth?: string | null,
    ) =>
        "/api/v1/file-status?" +
        new URLSearchParams({
            path,
            request_id: requestId,
            ...(auth ? { auth } : {}),
        }),
    watchFileRequestStatus: watchFileRequestStatusMock,
}));

vi.mock("react", () => ({
    useState<T>(initial: T | (() => T)) {
        const index = hookState.stateIndex++;
        if (!(index in hookState.states)) {
            hookState.states[index] =
                typeof initial === "function"
                    ? (initial as () => T)()
                    : initial;
        }
        const setState = (next: T | ((prev: T) => T)) => {
            hookState.states[index] =
                typeof next === "function"
                    ? (next as (prev: T) => T)(hookState.states[index] as T)
                    : next;
        };
        return [hookState.states[index] as T, setState] as const;
    },
    useRef<T>(initial: T) {
        const index = hookState.refIndex++;
        if (!(index in hookState.refs)) {
            hookState.refs[index] = { current: initial };
        }
        return hookState.refs[index] as { current: T };
    },
    useMemo<T>(factory: () => T, deps: unknown[]) {
        const index = hookState.memoIndex++;
        const previous = hookState.memos[index];
        const changed =
            !previous ||
            deps.length !== previous.deps?.length ||
            deps.some((dep, i) => !Object.is(dep, previous.deps?.[i]));
        if (changed) hookState.memos[index] = { value: factory(), deps };
        return hookState.memos[index]!.value as T;
    },
    useEffect(effect: () => void | (() => void), deps?: unknown[]) {
        const index = hookState.effectIndex++;
        const previous = hookState.effects[index];
        const changed =
            !previous ||
            !deps ||
            !previous.deps ||
            deps.length !== previous.deps.length ||
            deps.some((dep, i) => !Object.is(dep, previous.deps![i]));
        if (changed) {
            previous?.cleanup?.();
            hookState.effects[index] = { deps, cleanup: effect() };
        }
    },
    useSyncExternalStore<T>(
        subscribe: (listener: () => void) => () => void,
        getSnapshot: () => T,
    ) {
        const index = hookState.effectIndex++;
        if (!hookState.effects[index]) {
            hookState.effects[index] = { cleanup: subscribe(() => {}) };
        }
        return getSnapshot();
    },
}));

const { codecError, usePlaybackStatus } = await import("./videoPlaybackStatus");

describe("usePlaybackStatus request-status polling stability", () => {
    beforeEach(() => {
        vi.useFakeTimers();
        hookState.states = [];
        hookState.refs = [];
        hookState.memos = [];
        hookState.effects = [];
        watchCallbacks.clear();
        watchFileRequestStatusMock.mockClear();
        vi.stubGlobal(
            "window",
            Object.assign(new EventTarget(), {
                location: { origin: "https://drive.example" },
                setTimeout: globalThis.setTimeout,
                clearTimeout: globalThis.clearTimeout,
                setInterval: globalThis.setInterval,
                clearInterval: globalThis.clearInterval,
            }),
        );
        vi.stubGlobal(
            "document",
            Object.assign(new EventTarget(), { hidden: false, scripts: [] }),
        );
        vi.stubGlobal("navigator", { onLine: true });
    });

    afterEach(() => {
        for (const effect of hookState.effects) effect.cleanup?.();
        vi.useRealTimers();
        vi.unstubAllGlobals();
    });

    it("keeps polling through internal phases and seek attempts and polls post-ready errors", () => {
        const source =
            "https://drive.example/file?path=%2Fclip.mkv&request_id=req-1";
        const activeAdapter: { current: MoviPlayerAdapter | null } = {
            current: null,
        };
        const render = () => {
            hookState.stateIndex = 0;
            hookState.refIndex = 0;
            hookState.memoIndex = 0;
            hookState.effectIndex = 0;
            return usePlaybackStatus(source, activeAdapter);
        };

        let status = render();
        status.transition("engine-loaded");
        status = render();
        // Phase "player" / short startup stays quiet for 500ms before polling.
        expect(watchFileRequestStatusMock).not.toHaveBeenCalled();

        vi.advanceTimersByTime(500);
        status = render();
        expect(watchFileRequestStatusMock).toHaveBeenCalledTimes(1);
        const stop = watchCallbacks.get(
            "/api/v1/file-status?path=%2Fclip.mkv&request_id=req-1",
        )?.stop;
        expect(stop).toBeDefined();

        // Transitioning opening -> preparing must NOT restart polling.
        status.transition("trackschange");
        status = render();
        expect(watchFileRequestStatusMock).toHaveBeenCalledTimes(1);
        expect(stop).not.toHaveBeenCalled();

        // Becoming ready stops polling cleanly.
        status.transition("loadedmetadata");
        status = render();
        expect(stop).toHaveBeenCalledOnce();

        // Post-ready error starts polling immediately (except codecError).
        status.setPlaybackError("The video could not play.");
        status = render();
        expect(watchFileRequestStatusMock).toHaveBeenCalledTimes(2);
        status.setPlaybackError(codecError("hevc"));
        status = render();
        expect(stop).toHaveBeenCalledTimes(1);

        // Buffering -> seeking + seekAttempt increments must NOT restart polling.
        status.setPlaybackError("");
        const buffer = {
            ranges: [{ start: 0, end: 10 }],
            received: 1024,
            bytesPerSecond: 512,
            measured: true,
            decodedSeconds: 0,
            deliveryWaiting: true,
            decodeBound: false,
            softwareDecoding: false,
        };
        status.recordWaitStart(buffer, "buffering");
        status = render();
        expect(watchFileRequestStatusMock).toHaveBeenCalledTimes(3);

        status.recordSeek(false);
        status.recordWaitStart(buffer, "seeking");
        status = render();
        status.recordSeek(true);
        status = render();
        expect(watchFileRequestStatusMock).toHaveBeenCalledTimes(3);
    });

    it("uses the cumulative byte count as the baseline for a later seek", () => {
        const source =
            "https://drive.example/file?path=%2Fclip.mkv&request_id=req-1";
        const cumulativeBytes = 9000;
        const activeAdapter = {
            current: {
                bufferSnapshot: () => ({
                    ranges: [],
                    received: cumulativeBytes,
                    bytesPerSecond: 0,
                    measured: true,
                    decodedSeconds: 0,
                    deliveryWaiting: false,
                    decodeBound: false,
                    softwareDecoding: false,
                }),
                currentTime: () => 5,
                isExpectingVideo: () => true,
                waitClockSample: () => ({
                    received: cumulativeBytes,
                    decodedSeconds: 0,
                    currentTime: 5,
                    paused: false,
                    seeking: true,
                }),
                diagnosticsMedia: () => null,
            } as unknown as MoviPlayerAdapter,
        };
        const render = () => {
            hookState.stateIndex = 0;
            hookState.refIndex = 0;
            hookState.memoIndex = 0;
            hookState.effectIndex = 0;
            return usePlaybackStatus(source, activeAdapter);
        };

        let status = render();
        status.transition("loadedmetadata");
        status = render();
        status.recordSeek(false);
        status.recordWaitStart(
            {
                ranges: [],
                received: cumulativeBytes + 400,
                bytesPerSecond: 0,
                measured: true,
                decodedSeconds: 0,
                deliveryWaiting: false,
                decodeBound: false,
                softwareDecoding: false,
            },
            "seeking",
        );
        status = render();

        expect(status.transfer?.received).toBe(400);
    });

    it("reads live adapter position and render-deadline evidence even when called from initial-render closures", () => {
        const source =
            "https://drive.example/file?path=%2Fclip.mkv&request_id=req-1";
        const activeAdapter: { current: MoviPlayerAdapter | null } = {
            current: null,
        };

        const render = () => {
            hookState.stateIndex = 0;
            hookState.refIndex = 0;
            hookState.memoIndex = 0;
            hookState.effectIndex = 0;
            return usePlaybackStatus(source, activeAdapter);
        };

        // Capture callbacks on initial render while activeAdapter.current is still null.
        const initialCallbacks = render();

        let currentTime = 2;
        activeAdapter.current = {
            bufferSnapshot: () => ({
                ranges: [{ start: 0, end: 10 }],
                received: 5000,
                bytesPerSecond: 1000,
                measured: true,
                decodedSeconds: 0.5,
                deliveryWaiting: false,
                decodeBound: false,
                presentationDeadlineMissedAtMs: performance.now(),
                softwareDecoding: false,
            }),
            currentTime: () => currentTime,
            isExpectingVideo: () => true,
            waitClockSample: () => ({
                received: 5000,
                decodedSeconds: 0.5,
                currentTime,
                paused: false,
                seeking: false,
            }),
            diagnosticsMedia: () => ({
                currentTime,
                playbackRate: 1,
                buffer: {
                    ranges: [{ start: 0, end: 10 }],
                    received: 5000,
                    bytesPerSecond: 1000,
                    measured: true,
                    decodedSeconds: 0.5,
                    deliveryWaiting: false,
                    decodeBound: false,
                    softwareDecoding: false,
                },
            }),
        } as unknown as MoviPlayerAdapter;

        initialCallbacks.transition("loadedmetadata");
        render();

        // Seek wait started via initialCallbacks must capture live currentTime = 2.00 s.
        initialCallbacks.recordSeek(false);
        initialCallbacks.recordWaitStart(
            activeAdapter.current.bufferSnapshot()!,
            "seeking",
        );
        render();

        currentTime = 2.8;
        initialCallbacks.transition("seeked");
        render();

        const seekReport = initialCallbacks.captureReport();
        expect(seekReport).toContain("Wait started at: 2.00 s");

        // Buffering wait started via initialCallbacks must preserve render-contended wait copy.
        initialCallbacks.recordRenderDeadline(performance.now());
        initialCallbacks.recordWaitStart(
            {
                ranges: [{ start: 0, end: 10 }],
                received: 5000,
                bytesPerSecond: 1000,
                measured: true,
                decodedSeconds: 0.5,
                deliveryWaiting: false,
                decodeBound: false,
                presentationDeadlineMissedAtMs: undefined,
                softwareDecoding: false,
            },
            "buffering",
        );
        const bufferingView = render();
        expect(bufferingView.copy).toBe(
            "This browser is taking longer to display video frames.",
        );
        expect(initialCallbacks.captureReport()).toContain(
            "Browser rendering delay at wait start: Observed",
        );
    });
});

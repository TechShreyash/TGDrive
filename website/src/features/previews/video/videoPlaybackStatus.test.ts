import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { VideoLoadState } from "./PlaybackStatusEngine";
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
        return hookState.memos[index].value as T;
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
}));

const { initialVideoLoadState, usePlaybackStatus } =
    await import("./videoPlaybackStatus");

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

    it("keeps polling through internal phases and seek attempts", () => {
        const source =
            "https://drive.example/file?path=%2Fclip.mkv&request_id=req-1";
        const activeAdapter: { current: MoviPlayerAdapter | null } = {
            current: null,
        };
        const render = (
            phase: VideoLoadState["phase"],
            seekAttempt: number,
        ) => {
            hookState.stateIndex = 0;
            hookState.refIndex = 0;
            hookState.memoIndex = 0;
            hookState.effectIndex = 0;
            return usePlaybackStatus(
                source,
                { phase, ready: phase === "ready" },
                seekAttempt,
                activeAdapter,
            );
        };

        render("opening", 0);
        expect(watchFileRequestStatusMock).toHaveBeenCalledTimes(1);
        const stop = watchCallbacks.get(
            "/api/v1/file-status?path=%2Fclip.mkv&request_id=req-1",
        )?.stop;
        expect(stop).toBeDefined();

        render("preparing", 0);
        render("buffering", 1);
        render("seeking", 2);
        expect(watchFileRequestStatusMock).toHaveBeenCalledTimes(1);
        expect(stop).not.toHaveBeenCalled();

        render("ready", 2);
        expect(stop).toHaveBeenCalledOnce();
        render("buffering", 3);
        expect(watchFileRequestStatusMock).toHaveBeenCalledTimes(2);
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
                isExpectingPicture: () => true,
                waitClockSample: () => null,
                diagnosticsMedia: () => null,
            } as unknown as MoviPlayerAdapter,
        };
        const render = () => {
            hookState.stateIndex = 0;
            hookState.refIndex = 0;
            hookState.memoIndex = 0;
            hookState.effectIndex = 0;
            return usePlaybackStatus(
                source,
                { phase: "seeking", ready: true },
                1,
                activeAdapter,
            );
        };

        let status = render();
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
        let state: VideoLoadState = initialVideoLoadState;
        let seekAttempt = 0;

        const render = () => {
            hookState.stateIndex = 0;
            hookState.refIndex = 0;
            hookState.memoIndex = 0;
            hookState.effectIndex = 0;
            return usePlaybackStatus(source, state, seekAttempt, activeAdapter);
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
            isExpectingPicture: () => true,
            waitClockSample: () => null,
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

        state = { phase: "ready", ready: true };
        render();

        // Seek wait started via initialCallbacks must capture live currentTime = 2.00 s.
        seekAttempt = 1;
        render();
        initialCallbacks.recordSeek(false);
        initialCallbacks.recordWaitStart(
            activeAdapter.current.bufferSnapshot()!,
            "seeking",
        );
        state = { phase: "seeking", ready: true };
        render();

        currentTime = 2.8;
        state = { phase: "ready", ready: true };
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
        state = { phase: "buffering", ready: true };
        const bufferingView = render();
        expect(bufferingView.copy).toBe(
            "This browser is taking longer to display video frames.",
        );
        expect(initialCallbacks.captureReport()).toContain(
            "Browser rendering delay at wait start: Observed",
        );
    });
});

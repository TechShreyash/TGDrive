import { beforeEach, describe, expect, it, vi } from "vitest";
import {
    trackAudioProgress,
    type AudioProgress,
    type AudioResume,
} from "./audioProgress";
import type { ReaderProgress, ReaderProgressMode } from "./ReaderProgress";

/** An audio element that seeks like a browser: at once, then with events. */
class FakeAudio extends EventTarget {
    duration = NaN;
    ended = false;
    paused = true;
    #time = 0;
    get currentTime() {
        return this.#time;
    }
    set currentTime(value: number) {
        this.#time = value;
        this.fire("seeking");
        this.fire("seeked");
    }
    fire(type: string) {
        this.dispatchEvent(new Event(type));
    }
    /** Playback reaches a time without a seek. */
    reach(value: number) {
        this.#time = value;
        this.fire("timeupdate");
    }
    load(duration = 600) {
        this.duration = duration;
        this.fire("loadedmetadata");
    }
    play() {
        this.paused = false;
        this.fire("play");
    }
}

let audio: FakeAudio;
let clock: number;
let page: EventTarget;
const saves: number[] = [];
const resumes: (AudioResume | null)[] = [];
const problems: string[] = [];
let calls: string[];
let closed: number | undefined;
let tracked: AudioProgress;

async function track(
    saved: number | null | Error,
    mode: ReaderProgressMode | null = "server",
) {
    const progress = {
        load: async () => {
            if (saved instanceof Error) throw saved;
            return saved === null
                ? null
                : {
                      position_seconds: saved,
                      duration_seconds: 600,
                      updated_at: 1,
                  };
        },
        observeActivation: () => calls.push("observe"),
        start: async () => void calls.push("start"),
        save: async (value: { position_seconds: number }) =>
            void saves.push(value.position_seconds),
        pagehide: () => calls.push("pagehide"),
        close: (value?: { position_seconds: number }) => {
            closed = value?.position_seconds;
        },
    };
    const createProgress = vi.fn(
        () => progress as unknown as ReaderProgress<"video">,
    );
    tracked = trackAudioProgress(audio, {
        fileId: "song",
        mode,
        onResume: (value) => resumes.push(value),
        onProblem: (message) => problems.push(message),
        now: () => clock,
        createProgress: createProgress as never,
        page,
    });
    await Promise.resolve();
    await Promise.resolve();
    return createProgress;
}

beforeEach(() => {
    audio = new FakeAudio();
    page = new EventTarget();
    clock = 0;
    calls = [];
    closed = undefined;
    saves.length = resumes.length = problems.length = 0;
});

describe("saved audio positions", () => {
    it("goes to the saved position, and opening a file saves nothing", async () => {
        const create = await track(90);
        expect(create).toHaveBeenCalledWith(
            expect.objectContaining({ kind: "video", media: "audio" }),
        );
        audio.load();
        expect(audio.currentTime).toBe(90);
        expect(resumes).toEqual([{ time: 90, applied: true }]);
        tracked.dispose();
        expect(saves).toEqual([]);
        expect(calls).toEqual([]);
        expect(closed).toBeUndefined();
    });

    it("saves while playing, on pause and at the end like video", async () => {
        await track(null);
        audio.load();
        audio.play();
        expect(calls).toEqual(["observe", "start"]);
        audio.reach(1);
        clock = 10_000;
        audio.reach(11);
        clock = 31_000;
        audio.reach(32);
        audio.reach(33);
        audio.fire("pause");
        expect(saves).toEqual([1, 32, 33]);
        audio.ended = true;
        audio.fire("ended");
        expect(saves.at(-1)).toBe(0);
    });

    it("saves a visitor's position every five seconds", async () => {
        await track(null, "share");
        audio.load();
        audio.play();
        audio.reach(1);
        clock = 6000;
        audio.reach(7);
        expect(saves).toEqual([1, 7]);
    });

    it("offers a position that arrives after playback started", async () => {
        const loading = track(90);
        audio.load();
        audio.play();
        audio.reach(1);
        await loading;
        expect(audio.currentTime).toBe(1);
        expect(resumes).toEqual([{ time: 90, applied: false }]);
        // The stored position must survive until there is an answer.
        audio.fire("pause");
        expect(saves).toEqual([]);
        tracked.continueSaved();
        expect(audio.currentTime).toBe(90);
        expect(resumes.at(-1)).toEqual({ time: 90, applied: true });
        audio.fire("pause");
        expect(saves).toEqual([90]);
    });

    it("keeps playing from here when the listener wants that", async () => {
        const loading = track(90);
        audio.load();
        audio.play();
        audio.reach(4);
        await loading;
        tracked.keepPlaying();
        expect(resumes.at(-1)).toBeNull();
        expect(saves).toEqual([4]);
        expect(calls).toContain("start");
    });

    it("starts over and forgets the saved position at once", async () => {
        await track(90);
        audio.load();
        tracked.startOver();
        expect(audio.currentTime).toBe(0);
        expect(resumes.at(-1)).toBeNull();
        expect(calls).toEqual(["observe", "start"]);
        expect(saves.at(-1)).toBe(0);
        tracked.dispose();
        expect(closed).toBe(0);
    });

    it("lets the listener's own seek win", async () => {
        const loading = track(90);
        audio.load();
        audio.currentTime = 200;
        await loading;
        expect(audio.currentTime).toBe(200);
        audio.play();
        audio.fire("pause");
        expect(saves).toEqual([200]);
        tracked.dispose();
        expect(closed).toBe(200);
    });

    it("skips a position close to the start or the end", async () => {
        await track(599);
        audio.load();
        expect(audio.currentTime).toBe(0);
        expect(resumes).toEqual([]);
    });

    it("does not overwrite a position it could not read", async () => {
        await track(new Error("offline"));
        audio.load();
        audio.play();
        audio.reach(50);
        audio.fire("pause");
        tracked.dispose();
        expect(saves).toEqual([]);
        expect(closed).toBeUndefined();
        expect(problems[0]).toContain("your saved position is unchanged");
    });

    it("saves a visitor's jump that was made before the mode was known", async () => {
        audio.load();
        audio.currentTime = 90;
        await track(null, "share");
        expect(calls).toContain("start");
        expect(saves).toEqual([90]);
    });

    it("takes over from playback that began before the mode was known", async () => {
        audio.load();
        audio.play();
        audio.reach(3);
        await track(null);
        expect(calls).toEqual(["observe", "start"]);
        tracked.dispose();
        expect(closed).toBe(3);
        // Nothing listens to the element any more.
        audio.fire("pause");
        expect(saves).toEqual([]);
    });
});

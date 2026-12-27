import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { UploadWakeLock } from "./uploadWakeLock";

const page = Object.assign(new EventTarget(), { visibilityState: "visible" });
const locks: { released: boolean; release: () => Promise<void> }[] = [];
const flush = () => new Promise((resolve) => setTimeout(resolve));
const held = () => locks.filter((lock) => !lock.released).length;

beforeEach(() => {
    locks.length = 0;
    page.visibilityState = "visible";
    vi.stubGlobal("document", page);
    vi.stubGlobal("navigator", {
        wakeLock: {
            request: async () => {
                const lock = {
                    released: false,
                    release: async () => {
                        lock.released = true;
                    },
                };
                locks.push(lock);
                return lock;
            },
        },
    });
});
afterEach(() => vi.unstubAllGlobals());

it("holds one screen lock while sending and takes it again after the page returns", async () => {
    const wakeLock = new UploadWakeLock();
    wakeLock.set(true);
    wakeLock.set(true);
    await flush();
    expect(locks).toHaveLength(1);
    // The browser releases the lock itself when the page is hidden.
    page.visibilityState = "hidden";
    locks[0]!.released = true;
    page.dispatchEvent(new Event("visibilitychange"));
    await flush();
    expect(locks).toHaveLength(1);
    page.visibilityState = "visible";
    page.dispatchEvent(new Event("visibilitychange"));
    await flush();
    expect(held()).toBe(1);
    wakeLock.set(false);
    await flush();
    expect(held()).toBe(0);
    page.dispatchEvent(new Event("visibilitychange"));
    await flush();
    expect(locks).toHaveLength(2);
});

it("releases a lock that arrives after sending ended", async () => {
    const wakeLock = new UploadWakeLock();
    wakeLock.set(true);
    wakeLock.set(false);
    await flush();
    expect(held()).toBe(0);
});

it("does nothing in a browser without wake locks", () => {
    vi.stubGlobal("navigator", {});
    expect(() => new UploadWakeLock().set(true)).not.toThrow();
});

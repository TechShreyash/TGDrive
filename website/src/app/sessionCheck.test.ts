import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "../shared/api";
import { keepDemoVisit, startSessionCheck } from "./sessionCheck";

const receive = vi.fn();
const unreachable = vi.fn();
let check: ReturnType<typeof startSessionCheck> | undefined;

beforeEach(() => {
    vi.useFakeTimers();
    vi.stubGlobal("window", new EventTarget());
    receive.mockReset();
    unreachable.mockReset();
});
afterEach(() => {
    check?.stop();
    check = undefined;
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
});

it.each([
    ["a dropped connection", new ApiError("Could not reach TGDrive.")],
    ["a restarting proxy", new ApiError("Bad gateway", 502)],
    ["a timeout", new ApiError("Too long", 408, "REQUEST_TIMEOUT")],
])("does not sign the owner out after %s", async (_name, error) => {
    const session = vi.spyOn(api, "session").mockRejectedValue(error);
    check = startSessionCheck(receive, unreachable);
    await vi.advanceTimersByTimeAsync(0);
    expect(unreachable).toHaveBeenCalledWith(error.message);
    await vi.advanceTimersByTimeAsync(3000);
    expect(session).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(5999);
    expect(session).toHaveBeenCalledTimes(2);
    expect(receive).not.toHaveBeenCalled();

    session.mockResolvedValue({ authenticated: true });
    await vi.advanceTimersByTimeAsync(1);
    expect(receive).toHaveBeenCalledWith(true);
    await vi.advanceTimersByTimeAsync(120000);
    expect(session).toHaveBeenCalledTimes(3);
});

it.each([
    ["an answer", () => Promise.resolve({ authenticated: false })],
    ["a 401", () => Promise.reject(new ApiError("Log in", 401))],
])("shows the login form after %s", async (_name, answer) => {
    vi.spyOn(api, "session").mockImplementation(answer);
    check = startSessionCheck(receive, unreachable);
    await vi.advanceTimersByTimeAsync(0);
    expect(receive).toHaveBeenCalledWith(false);
    expect(unreachable).not.toHaveBeenCalled();
});

it("asks again at once on request and when the browser is back online", async () => {
    const session = vi
        .spyOn(api, "session")
        .mockRejectedValue(new ApiError("Offline"));
    check = startSessionCheck(receive, unreachable);
    await vi.advanceTimersByTimeAsync(0);
    check.retry();
    await vi.advanceTimersByTimeAsync(0);
    expect(session).toHaveBeenCalledTimes(2);
    window.dispatchEvent(new Event("online"));
    await vi.advanceTimersByTimeAsync(0);
    expect(session).toHaveBeenCalledTimes(3);
    check.stop();
    await vi.advanceTimersByTimeAsync(120000);
    expect(session).toHaveBeenCalledTimes(3);
});

describe("an open demo", () => {
    const visitor = { authenticated: false, demo_open: true };

    it("starts a visit instead of showing the login form", async () => {
        const session = vi.spyOn(api, "session").mockResolvedValue(visitor);
        const start = vi
            .spyOn(api, "startDemoVisit")
            .mockRejectedValueOnce(new ApiError("Too many visits", 429))
            .mockResolvedValue({ renew_after: 10800 });
        const onVisit = vi.fn();
        check = startSessionCheck(receive, unreachable, onVisit);
        await vi.advanceTimersByTimeAsync(0);
        expect(unreachable).toHaveBeenCalledWith("Too many visits");
        expect(receive).not.toHaveBeenCalled();
        await vi.advanceTimersByTimeAsync(3000);
        expect(start).toHaveBeenCalledTimes(2);
        expect(onVisit).toHaveBeenCalledOnce();
        expect(receive).toHaveBeenCalledExactlyOnceWith(true);
        expect(session).toHaveBeenCalledTimes(2);
    });

    it.each([
        ["the owner asked to sign in", visitor, undefined],
        ["the demo has a login form", { authenticated: false }, vi.fn()],
    ])("keeps the form when %s", async (_name, answer, onVisit) => {
        vi.spyOn(api, "session").mockResolvedValue(answer);
        const start = vi.spyOn(api, "startDemoVisit");
        check = startSessionCheck(receive, unreachable, onVisit);
        await vi.advanceTimersByTimeAsync(0);
        expect(receive).toHaveBeenCalledWith(false);
        expect(start).not.toHaveBeenCalled();
    });

    it("shows the form when the server refuses the visit", async () => {
        vi.spyOn(api, "session").mockResolvedValue(visitor);
        vi.spyOn(api, "startDemoVisit").mockRejectedValue(
            new ApiError("Cross-origin requests are not allowed", 403),
        );
        check = startSessionCheck(receive, unreachable, vi.fn());
        await vi.advanceTimersByTimeAsync(0);
        expect(receive).toHaveBeenCalledWith(false);
    });

    it("extends the visit when the server says so, and stops with the page", async () => {
        const start = vi
            .spyOn(api, "startDemoVisit")
            .mockResolvedValueOnce({ renew_after: 10800 })
            .mockRejectedValueOnce(new ApiError("Offline"))
            // Longer than a browser timer can count.
            .mockResolvedValue({ renew_after: 90 * 86400 });
        const stop = keepDemoVisit();
        await vi.advanceTimersByTimeAsync(5 * 60_000);
        expect(start).toHaveBeenCalledTimes(1);
        await vi.advanceTimersByTimeAsync(10800_000 - 1);
        expect(start).toHaveBeenCalledTimes(1);
        await vi.advanceTimersByTimeAsync(1);
        expect(start).toHaveBeenCalledTimes(2);
        await vi.advanceTimersByTimeAsync(5 * 60_000);
        expect(start).toHaveBeenCalledTimes(3);
        await vi.advanceTimersByTimeAsync(60 * 60_000);
        expect(start).toHaveBeenCalledTimes(3);
        stop();
        await vi.advanceTimersByTimeAsync(24 * 3_600_000);
        expect(start).toHaveBeenCalledTimes(3);
    });
});

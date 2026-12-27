import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api, ApiError } from "../shared/api";
import { startSessionCheck } from "./sessionCheck";

const receive = vi.fn();
const unreachable = vi.fn();
let check: ReturnType<typeof startSessionCheck>;

beforeEach(() => {
    vi.useFakeTimers();
    vi.stubGlobal("window", new EventTarget());
    receive.mockReset();
    unreachable.mockReset();
});
afterEach(() => {
    check.stop();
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

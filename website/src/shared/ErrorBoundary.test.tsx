import { expect, it, vi } from "vitest";
import ErrorBoundary, { type ErrorBoundaryProps } from "./ErrorBoundary";
import { findButton } from "./testTree";

const props = (change: Partial<ErrorBoundaryProps> = {}) => ({
    children: "Files",
    resetKey: "/a",
    ...change,
});

/** React's own steps, without a browser: an error, then a render. */
function failed(change: Partial<ErrorBoundaryProps> = {}) {
    const boundary = new ErrorBoundary(props(change));
    boundary.state = {
        ...boundary.state,
        ...ErrorBoundary.getDerivedStateFromError(),
    };
    boundary.setState = vi.fn((state) => {
        boundary.state = { ...boundary.state, ...(state as object) };
    });
    return boundary;
}

it("shows its content until that content fails", () => {
    expect(new ErrorBoundary(props()).render()).toBe("Files");
    expect(failed().render()).not.toBe("Files");
});

it("tries the content again on request", () => {
    const boundary = failed();
    const button = findButton(boundary.render(), "Try Again");
    expect(button).toBeDefined();
    button?.props.onClick?.();
    expect(boundary.render()).toBe("Files");
});

it("recovers on another page, but not when the same page renders again", () => {
    const { state } = failed();
    expect(ErrorBoundary.getDerivedStateFromProps(props(), state)).toBeNull();
    expect(
        ErrorBoundary.getDerivedStateFromProps(
            props({ resetKey: "/b" }),
            state,
        ),
    ).toEqual({ failed: false, resetKey: "/b" });
});

it("leaves the notice to the caller when asked", () => {
    const boundary = failed({
        fallback: (retry) => {
            retry();
            return "Preview failed";
        },
    });
    expect(boundary.render()).toBe("Preview failed");
    expect(boundary.state.failed).toBe(false);
});

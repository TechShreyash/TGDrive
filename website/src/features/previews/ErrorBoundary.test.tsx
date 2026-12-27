import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import ErrorBoundary from "./ErrorBoundary";

// Server rendering has no error boundaries, so this follows React's own steps.
function boundary(resetKey: unknown) {
    const view = new ErrorBoundary({
        children: "content",
        resetKey,
        fallback: () => "fallback",
    });
    view.setState = (next) => {
        view.state = { ...view.state, ...(next as object) };
    };
    return view;
}

describe("a drawing failure inside one part of the page", () => {
    it("shows the fallback until the content is tried again", () => {
        const view = boundary("a");
        expect(renderToStaticMarkup(view.render())).toBe("content");
        view.setState(ErrorBoundary.getDerivedStateFromError());
        expect(renderToStaticMarkup(view.render())).toBe("fallback");
        view.retry();
        expect(renderToStaticMarkup(view.render())).toBe("content");
    });

    it("starts over for another file, not for another drawing of it", () => {
        const failed = { failed: true, resetKey: "a" };
        expect(
            ErrorBoundary.getDerivedStateFromProps({ resetKey: "a" }, failed),
        ).toBeNull();
        expect(
            ErrorBoundary.getDerivedStateFromProps({ resetKey: "b" }, failed),
        ).toEqual({ failed: false, resetKey: "b" });
    });
});

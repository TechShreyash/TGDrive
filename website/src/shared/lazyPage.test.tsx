import { Suspense, type ComponentType } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, it, vi } from "vitest";
import { lazyPage } from "./lazyPage";

const Hello = ({ name }: { name: string }) => <p>Hello {name}</p>;
const Missing = ({ name }: { name: string }) => <p>{name} is missing</p>;
const show = (Page: ComponentType<{ name: string }>) =>
    renderToStaticMarkup(
        <Suspense fallback="Loading">
            <Page name="Ada" />
        </Suspense>,
    );

it("opens a page without a pause once it was loaded ahead of need", async () => {
    const load = vi.fn(async () => ({ default: Hello }));
    const Page = lazyPage(load, Missing);
    expect(load).not.toHaveBeenCalled();
    Page.preload();
    await vi.waitFor(() => expect(show(Page)).toBe("<p>Hello Ada</p>"));
});

it("shows the fallback page when a script is gone after an update", async () => {
    const Page = lazyPage<{ name: string }>(async () => {
        throw new TypeError("Failed to fetch dynamically imported module");
    }, Missing);
    // Loading ahead of need fails quietly.
    Page.preload();
    expect(show(Page)).toContain("Loading");
    await vi.waitFor(() => expect(show(Page)).toBe("<p>Ada is missing</p>"));
});

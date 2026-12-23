import {
    Children,
    isValidElement,
    type ReactElement,
    type ReactNode,
} from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterAll, beforeAll, describe, expect, it, vi } from "vitest";
import { PageHeading, type PageHeadingProps } from "./AppShell";

function makeProps(
    overrides: Partial<PageHeadingProps> = {},
): PageHeadingProps {
    return {
        title: "Child",
        view: "files",
        currentPath: "/parent/child",
        auth: "",
        isPublic: false,
        isFiles: true,
        isSearch: false,
        isRecent: false,
        showCrumbs: true,
        crumbs: [
            { path: "/", name: "My Files" },
            { path: "/parent", name: "Projects" },
            { path: "/parent/child", name: "Child" },
        ],
        crumbsExpanded: false,
        onExpandCrumbs: () => {},
        mobile: false,
        navigationDrawer: false,
        search: {
            label: "Search Files and Folders",
            query: "",
            expanded: false,
            loading: false,
            inputRef: { current: null },
            triggerRef: { current: null },
            onReveal: () => {},
            onExpandedChange: () => {},
            onSubmit: () => {},
            onChange: () => {},
            onClear: () => {},
            onCompositionStart: () => {},
            onCompositionEnd: () => {},
            onEscape: () => {},
        },
        onNavigate: () => {},
        ...overrides,
    };
}

type ButtonProps = {
    children?: ReactNode;
    "aria-label"?: string;
    title?: string;
    onClick?: () => void;
};

function findButton(
    node: ReactNode,
    label: string,
): ReactElement<ButtonProps> | undefined {
    for (const child of Children.toArray(node)) {
        if (!isValidElement<ButtonProps>(child)) continue;
        if (child.type === "button" && child.props["aria-label"] === label)
            return child;
        const nested = findButton(child.props.children, label);
        if (nested) return nested;
    }
}

describe("file browser page heading", () => {
    beforeAll(() => {
        vi.stubGlobal("document", {
            body: {},
            addEventListener: () => {},
            removeEventListener: () => {},
        });
        vi.stubGlobal("window", {
            addEventListener: () => {},
            removeEventListener: () => {},
            matchMedia: () => ({
                matches: false,
                addEventListener: () => {},
                removeEventListener: () => {},
            }),
            localStorage: { getItem: () => null },
        });
    });

    afterAll(() => {
        vi.unstubAllGlobals();
    });

    it("shows a parent-folder back button beside a nested My Files title and navigates to the parent crumb", () => {
        const onNavigate = vi.fn();
        const view = PageHeading(makeProps({ onNavigate }));
        const html = renderToStaticMarkup(view);

        expect(html).toContain(
            'class="icon-button folder-back-button" aria-label="Back to Projects" title="Back to Projects"',
        );
        expect(html.indexOf('aria-label="Back to Projects"')).toBeLessThan(
            html.indexOf("<h1"),
        );

        findButton(view, "Back to Projects")?.props.onClick?.();
        expect(onNavigate).toHaveBeenCalledWith("/parent", "files", "");
    });

    it("navigates to the parent crumb of a public shared folder and preserves share auth", () => {
        const onNavigate = vi.fn();
        const view = PageHeading(
            makeProps({
                isPublic: true,
                auth: "share-secret",
                crumbs: [
                    { path: "/share_root", name: "Shared Files" },
                    { path: "/share_parent", name: "Shared Parent" },
                    { path: "/share_child", name: "Shared Child" },
                ],
                onNavigate,
            }),
        );
        const html = renderToStaticMarkup(view);
        expect(html).toContain('aria-label="Back to Shared Parent"');
        expect(html).toContain('title="Back to Shared Parent"');

        findButton(view, "Back to Shared Parent")?.props.onClick?.();
        expect(onNavigate).toHaveBeenCalledWith(
            "/share_parent",
            "files",
            "share-secret",
        );
    });

    it("hides the back button at the root of My Files and public shared folders", () => {
        const privateRoot = renderToStaticMarkup(
            PageHeading(
                makeProps({
                    title: "My Files",
                    crumbs: [{ path: "/", name: "My Files" }],
                }),
            ),
        );
        const publicRoot = renderToStaticMarkup(
            PageHeading(
                makeProps({
                    isPublic: true,
                    title: "Shared Files",
                    crumbs: [{ path: "/share_root", name: "Shared Files" }],
                }),
            ),
        );
        expect(privateRoot).not.toContain("folder-back-button");
        expect(publicRoot).not.toContain("folder-back-button");
    });

    it.each([
        ["Search", { isSearch: true }],
        ["Trash", { view: "trash" as const }],
        ["Starred", { view: "starred" as const }],
        ["Recent", { isRecent: true }],
    ])("hides the back button in the %s view", (_name, overrides) => {
        const html = renderToStaticMarkup(PageHeading(makeProps(overrides)));
        expect(html).not.toContain("folder-back-button");
    });
});

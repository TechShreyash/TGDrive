import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { ApiError, errorMessage } from "./api";
import InlineNewFolder, {
    createdFolderCrumb,
    createInlineFolder,
    handleInlineNewFolderKeyDown,
} from "./InlineNewFolder";

describe("InlineNewFolder", () => {
    it("renders the closed New Folder trigger button inline without a nested modal", () => {
        const html = renderToStaticMarkup(
            createElement(InlineNewFolder, {
                parentPath: "/",
                onCreated: () => {},
            }),
        );
        expect(html).toContain("New Folder");
        expect(html).not.toContain("<dialog");
        expect(html).not.toContain("disabled=");
    });

    it("disables the New Folder trigger when requested", () => {
        const html = renderToStaticMarkup(
            createElement(InlineNewFolder, {
                parentPath: "/",
                disabled: true,
                onCreated: () => {},
            }),
        );
        expect(html).toContain('disabled=""');
    });

    it("cancels only the inline form on Escape and stops propagation", () => {
        const preventDefault = vi.fn();
        const stopPropagation = vi.fn();
        const onCancel = vi.fn();

        expect(
            handleInlineNewFolderKeyDown(
                { key: "Enter", preventDefault, stopPropagation },
                onCancel,
            ),
        ).toBe(false);
        expect(onCancel).not.toHaveBeenCalled();

        expect(
            handleInlineNewFolderKeyDown(
                { key: "Escape", preventDefault, stopPropagation },
                onCancel,
            ),
        ).toBe(true);
        expect(preventDefault).toHaveBeenCalledTimes(1);
        expect(stopPropagation).toHaveBeenCalledTimes(1);
        expect(onCancel).toHaveBeenCalledTimes(1);

        const busyCancel = vi.fn();
        expect(
            handleInlineNewFolderKeyDown(
                { key: "Escape", preventDefault, stopPropagation },
                busyCancel,
                true,
            ),
        ).toBe(true);
        expect(preventDefault).toHaveBeenCalledTimes(2);
        expect(stopPropagation).toHaveBeenCalledTimes(2);
        expect(busyCancel).not.toHaveBeenCalled();
    });

    it("creates a subfolder under the current parent and returns its metadata", async () => {
        const created = {
            status: "ok" as const,
            id: "sub-1",
            path: "/parent-1",
            name: "Invoices",
        };
        const create = vi.fn(async () => created);

        const result = await createInlineFolder(
            "/parent-1",
            "Invoices",
            create,
        );
        expect(create).toHaveBeenCalledWith("/parent-1", "Invoices");
        expect(result).toEqual(created);
    });

    it("computes the auto-enter breadcrumb crumb at root and nested paths", () => {
        expect(
            createdFolderCrumb({
                status: "ok",
                id: "alpha",
                path: "/",
                name: "Alpha",
            }),
        ).toEqual({ path: "/alpha", name: "Alpha" });
        expect(
            createdFolderCrumb({
                status: "ok",
                id: "beta",
                path: "/alpha",
                name: "Beta",
            }),
        ).toEqual({ path: "/alpha/beta", name: "Beta" });
    });

    it("rejects blank folder names without calling the API", async () => {
        const create = vi.fn();
        await expect(createInlineFolder("/", "   ", create)).rejects.toThrow(
            "Folder name cannot be empty.",
        );
        expect(create).not.toHaveBeenCalled();
    });

    it("surfaces duplicate-name API errors unchanged", async () => {
        const create = vi.fn(async () => {
            throw new ApiError(
                "An item with this name already exists",
                409,
                "DUPLICATE_NAME",
            );
        });
        await expect(createInlineFolder("/", "Docs", create)).rejects.toSatisfy(
            (cause: unknown) =>
                errorMessage(cause) === "An item with this name already exists",
        );
    });
});

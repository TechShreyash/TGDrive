import { describe, expect, it } from "vitest";
import { ApiError } from "../../shared/api";
import type { DriveItem } from "../../shared/types";
import {
    breadcrumbsFromFolder,
    initialMoveTrail,
    initialSourceNames,
} from "./dialogBreadcrumbs";
import { isPublicExposureError } from "./PublicExposureNotice";

const item = (
    id: string,
    path: string,
    parent_names?: string[],
): DriveItem => ({
    id,
    name: id,
    path,
    type: "file",
    parent_names,
});

describe("dialogBreadcrumbs", () => {
    it("builds root and nested initial trails from selected items", () => {
        expect(initialMoveTrail([item("a", "/")], "/")).toEqual([
            { path: "/", name: "My Files" },
        ]);
        expect(initialMoveTrail([item("a", "/p", ["Parent"])], "/p")).toEqual([
            { path: "/", name: "My Files" },
            { path: "/p", name: "Parent" },
        ]);
        expect(initialMoveTrail([item("a", "/p")], "/p")).toEqual([
            { path: "/", name: "My Files" },
            { path: "/p", name: "Current folder" },
        ]);
    });

    it("builds source path labels and replaces placeholders with server breadcrumbs", () => {
        expect(initialSourceNames([item("a", "/")], "/")).toEqual(["My Files"]);
        expect(
            initialSourceNames(
                [item("a", "/p/c", ["Parent", "Child"])],
                "/p/c",
            ),
        ).toEqual(["My Files", "Parent", "Child"]);

        expect(
            breadcrumbsFromFolder([
                { path: "/", name: "Root" },
                { path: "/p", name: "Projects" },
                { path: "/c", name: "2026" },
            ]),
        ).toEqual({
            sourceNames: ["My Files", "Projects", "2026"],
            trail: [
                { path: "/", name: "My Files" },
                { path: "/p", name: "Projects" },
                { path: "/c", name: "2026" },
            ],
        });
    });
});

describe("isPublicExposureError", () => {
    it("matches PUBLIC_EXPOSURE ApiErrors and rejects unrelated errors", () => {
        expect(
            isPublicExposureError(
                new ApiError(
                    "Confirmation required",
                    409,
                    "PUBLIC_EXPOSURE_CONFIRMATION_REQUIRED",
                ),
            ),
        ).toBe(true);
        expect(
            isPublicExposureError(new ApiError("Not found", 404, "NOT_FOUND")),
        ).toBe(false);
        expect(isPublicExposureError(new Error("PUBLIC_EXPOSURE"))).toBe(false);
    });
});

import { describe, expect, it } from "vitest";
import { ApiError } from "../../shared/api";
import { isPublicExposureError } from "./PublicExposureNotice";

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

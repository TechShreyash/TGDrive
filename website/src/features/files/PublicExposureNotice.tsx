import { ApiError } from "../../shared/api";

export const PUBLIC_EXPOSURE_MOVE_MESSAGE =
    "This move would make some files accessible through a public folder link. Confirm below to continue.";

export const PUBLIC_EXPOSURE_COPY_MESSAGE =
    "These copies would be accessible through a public folder link. Confirm below to continue.";

export const PUBLIC_EXPOSURE_RESTORE_MESSAGE =
    "The destination has an active public folder link. Restoring these items will make them accessible to anyone with that link. Previously revoked item links stay revoked.";

export function isPublicExposureError(error: unknown): boolean {
    return error instanceof ApiError && error.code.includes("PUBLIC_EXPOSURE");
}

export function PublicExposureConfirmation({
    checked,
    label,
    onChange,
}: {
    checked: boolean;
    label: string;
    onChange: (checked: boolean) => void;
}) {
    return (
        <label className="check-field">
            <input
                type="checkbox"
                checked={checked}
                onChange={(event) => onChange(event.target.checked)}
            />
            <span>{label}</span>
        </label>
    );
}

import { Button } from "@mantine/core";
import { ErrorNotice, Spinner } from "../../shared/components";
import type { SettingChange } from "./settingChanges";

/** Appears with the first change and stays in view until it is saved. */
export default function SettingsSaveBar({
    changes,
    error,
    conflict,
    busy,
    refreshing,
    onDiscard,
}: {
    changes: SettingChange[];
    error: string;
    conflict: boolean;
    busy: boolean;
    refreshing: boolean;
    onDiscard: () => void;
}) {
    if (!changes.length && !error && !conflict) return null;
    return (
        <div className="settings-save">
            <ErrorNotice message={error} />
            <div className="settings-save-text">
                <strong role="status">
                    {conflict
                        ? "Settings changed elsewhere"
                        : "Unsaved changes"}
                </strong>
                <p>
                    {changes.map(({ key, label, from, to }, index) => (
                        <span key={key}>
                            {index > 0 && " · "}
                            {label}: {from} → <b>{to}</b>
                        </span>
                    ))}
                </p>
            </div>
            <div className="settings-save-actions">
                <Button
                    type="button"
                    className="secondary-button"
                    variant="default"
                    disabled={busy || refreshing}
                    onClick={onDiscard}
                >
                    {refreshing && <Spinner />}
                    {refreshing
                        ? "Refreshing…"
                        : conflict
                          ? "Reload Latest Settings"
                          : "Discard changes"}
                </Button>
                <Button
                    className="primary-button"
                    type="submit"
                    aria-label="Save Performance Settings"
                    disabled={busy || conflict || !changes.length}
                >
                    {busy && <Spinner />}
                    {busy ? "Saving…" : "Save changes"}
                </Button>
            </div>
        </div>
    );
}

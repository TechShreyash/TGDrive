import { useEffect, useRef, useState } from "react";
import { PasswordInput } from "@mantine/core";
import { errorMessage } from "../../shared/api";
import { ErrorNotice, Modal } from "../../shared/components";
import type { PdfPasswordOperation } from "../../shared/types";
import { PdfPasswordFields } from "../files/PdfPasswordDialog";
import { transfers } from "./transfers";

export function BotIntakeReviewModal({
    name,
    jobId,
    run,
    onClose,
}: {
    name: string;
    jobId: string;
    run: (task: Promise<unknown>) => void;
    onClose: () => void;
}) {
    const [saving, setSaving] = useState(false);
    return (
        <Modal
            title="Review temporary copy"
            initialFocus="[data-review-later]"
            onClose={() => {
                if (!saving) onClose();
            }}
        >
            <p>
                Check your private storage channel in Telegram for the temporary
                copy of {name}. Older imports may use the channel you configured
                for intake. If you can identify the temporary copy, remove it
                there.
            </p>
            <p>Confirm after checking the channel to clear this notice.</p>
            <div className="dialog-actions">
                <button
                    type="button"
                    className="secondary-button"
                    data-review-later
                    disabled={saving}
                    onClick={onClose}
                >
                    Review later
                </button>
                <button
                    type="button"
                    className="primary-button"
                    disabled={saving}
                    onClick={() => {
                        setSaving(true);
                        run(
                            transfers
                                .reviewBotIntake(jobId)
                                .then(() => onClose())
                                .finally(() => setSaving(false)),
                        );
                    }}
                >
                    {saving ? "Confirming…" : "Confirm review"}
                </button>
            </div>
        </Modal>
    );
}

export function ArchivePasswordRetryModal({
    itemKey,
    name,
    operation,
    password,
    newPassword,
    error,
    onPasswordChange,
    onNewPasswordChange,
    onErrorChange,
    onClose,
}: {
    itemKey: string;
    name: string;
    operation?: PdfPasswordOperation;
    password: string;
    newPassword: string;
    error: string;
    onPasswordChange: (value: string) => void;
    onNewPasswordChange: (value: string) => void;
    onErrorChange: (value: string) => void;
    onClose: () => void;
}) {
    const [saving, setSaving] = useState(false);
    const formRef = useRef<HTMLFormElement>(null);
    useEffect(() => {
        if (error && !saving) formRef.current?.querySelector("input")?.focus();
    }, [error, saving]);
    const missingPassword =
        (operation !== "add" && !password) ||
        (!!operation && operation !== "remove" && !newPassword);
    return (
        <Modal
            title={
                operation
                    ? {
                          add: "Retry adding PDF password",
                          change: "Retry changing PDF password",
                          remove: "Retry removing PDF password",
                      }[operation]
                    : "Retry password-protected ZIP"
            }
            description={name}
            onClose={() => !saving && onClose()}
        >
            <form
                ref={formRef}
                onSubmit={(event) => {
                    event.preventDefault();
                    if (missingPassword || saving) return;
                    onErrorChange("");
                    setSaving(true);
                    void transfers
                        .retry(
                            itemKey,
                            password || undefined,
                            newPassword || undefined,
                        )
                        .then(() => onClose())
                        .catch((cause: unknown) =>
                            onErrorChange(errorMessage(cause)),
                        )
                        .finally(() => setSaving(false));
                }}
            >
                {operation ? (
                    <PdfPasswordFields
                        operation={operation}
                        password={password}
                        setPassword={onPasswordChange}
                        newPassword={newPassword}
                        setNewPassword={onNewPasswordChange}
                        busy={saving}
                    />
                ) : (
                    <PasswordInput
                        label="ZIP password"
                        value={password}
                        required
                        maxLength={255}
                        autoComplete="off"
                        disabled={saving}
                        onChange={(event) =>
                            onPasswordChange(event.currentTarget.value)
                        }
                    />
                )}
                <ErrorNotice message={error} />
                <div className="dialog-actions">
                    <button
                        className="secondary-button"
                        type="button"
                        disabled={saving}
                        onClick={onClose}
                    >
                        Cancel
                    </button>
                    <button
                        className="primary-button"
                        disabled={missingPassword || saving}
                    >
                        Retry
                    </button>
                </div>
            </form>
        </Modal>
    );
}

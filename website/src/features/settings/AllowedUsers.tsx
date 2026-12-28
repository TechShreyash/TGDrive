import { useRef, useState, type FormEvent } from "react";
import { Button, TextInput } from "@mantine/core";
import { Pencil, UserRound, Users, X } from "lucide-react";
import {
    api,
    errorMessage,
    type AllowedUser,
    type BotUploadSettings,
} from "../../shared/api";
import { ErrorNotice, Modal } from "../../shared/components";
import { parseUserId, userLabel } from "./allowedUsers";
import { SettingRow, SettingsCard } from "./SettingsCard";

export default function AllowedUsers({
    settings,
    demoMode,
    onSaved,
}: {
    settings: BotUploadSettings;
    demoMode: boolean;
    onSaved: (value: BotUploadSettings) => void;
}) {
    const [identity, setIdentity] = useState("");
    const [name, setName] = useState("");
    const [editing, setEditing] = useState<AllowedUser | null>(null);
    const [removing, setRemoving] = useState<AllowedUser | null>(null);
    const [busy, setBusy] = useState(false);
    const [identityError, setIdentityError] = useState("");
    const [error, setError] = useState("");
    const [notice, setNotice] = useState("");
    const identityField = useRef<HTMLInputElement>(null);
    const nameField = useRef<HTMLInputElement>(null);
    const users = settings.allowed_users;

    const reset = () => {
        setEditing(null);
        setIdentity("");
        setName("");
        setIdentityError("");
        setError("");
    };
    const change = async (
        action: () => Promise<BotUploadSettings>,
        saved: string,
    ) => {
        setBusy(true);
        setError("");
        setNotice("");
        try {
            onSaved(await action());
            reset();
            setRemoving(null);
            setNotice(saved);
            return true;
        } catch (cause) {
            setError(errorMessage(cause));
            return false;
        } finally {
            setBusy(false);
        }
    };
    const submit = async (event: FormEvent) => {
        event.preventDefault();
        if (demoMode || busy || !users) return;
        const parsed = editing ?? parseUserId(identity, users);
        if ("error" in parsed) {
            setIdentityError(parsed.error);
            identityField.current?.focus();
            return;
        }
        const user = { id: parsed.id, name: name.trim() || null };
        const done = await change(
            () =>
                editing
                    ? api.renameAllowedUser(user)
                    : api.saveAllowedUser(user),
            editing
                ? "Nickname saved."
                : `${userLabel(user)} can now send files to the bot.`,
        );
        if (done) identityField.current?.focus();
    };
    return (
        <SettingsCard
            id="allowed-users"
            region
            title="Allowed users"
            icon={Users}
            description="Only these people can send files to your bot."
        >
            {users === null ? (
                <p className="settings-empty">
                    Telegram user IDs and nicknames are hidden in the public
                    demo.
                </p>
            ) : (
                <>
                    {users.length > 0 ? (
                        <ul className="settings-list">
                            {users.map((user) => (
                                <li key={user.id}>
                                    <UserRound size={18} aria-hidden="true" />
                                    <span className="settings-list-text">
                                        <strong>{userLabel(user)}</strong>
                                        {user.name && <span>{user.id}</span>}
                                    </span>
                                    <button
                                        type="button"
                                        className="icon-button"
                                        aria-label={`Edit nickname for ${userLabel(user)}`}
                                        disabled={demoMode || busy}
                                        onClick={() => {
                                            reset();
                                            setNotice("");
                                            setEditing(user);
                                            setIdentity(String(user.id));
                                            setName(user.name ?? "");
                                            nameField.current?.focus();
                                        }}
                                    >
                                        <Pencil size={16} aria-hidden="true" />
                                    </button>
                                    <button
                                        type="button"
                                        className="icon-button"
                                        aria-label={`Remove ${userLabel(user)}`}
                                        disabled={demoMode || busy}
                                        onClick={() => {
                                            reset();
                                            setNotice("");
                                            setRemoving(user);
                                        }}
                                    >
                                        <X size={16} aria-hidden="true" />
                                    </button>
                                </li>
                            ))}
                        </ul>
                    ) : (
                        <p className="settings-empty">
                            <strong>No one can send files yet.</strong> Send
                            your bot a message to get your own user ID, then add
                            it here.
                        </p>
                    )}
                    {!settings.allowed_users_saved && users.length > 0 && (
                        <p>
                            This list comes from <code>TELEGRAM_ADMIN_IDS</code>
                            . After your first change here, TGDrive uses the
                            list on this page instead.
                        </p>
                    )}
                </>
            )}
            <form
                className="settings-form"
                aria-label={editing ? "Edit nickname" : "Add an allowed user"}
                noValidate
                onSubmit={(event) => void submit(event)}
            >
                <SettingRow
                    label="Telegram user ID"
                    labelFor="allowed-user-id"
                    description="The bot replies with this number when they send it a message."
                >
                    <TextInput
                        ref={identityField}
                        id="allowed-user-id"
                        inputMode="numeric"
                        autoComplete="off"
                        value={identity}
                        // Disabling a focused field would drop its focus.
                        readOnly={busy || editing !== null}
                        disabled={demoMode}
                        error={
                            identityError && (
                                <span role="alert">{identityError}</span>
                            )
                        }
                        onChange={(event) => {
                            setIdentity(event.currentTarget.value);
                            setIdentityError("");
                            setNotice("");
                        }}
                    />
                </SettingRow>
                <SettingRow
                    label="Nickname (optional)"
                    labelFor="allowed-user-name"
                >
                    <TextInput
                        ref={nameField}
                        id="allowed-user-name"
                        autoComplete="off"
                        maxLength={64}
                        value={name}
                        readOnly={busy}
                        disabled={demoMode}
                        onChange={(event) => {
                            setName(event.currentTarget.value);
                            setNotice("");
                        }}
                    />
                </SettingRow>
                <div className="settings-form-actions">
                    {editing && (
                        <Button
                            variant="subtle"
                            className="text-button"
                            disabled={busy}
                            onClick={reset}
                        >
                            Cancel
                        </Button>
                    )}
                    <Button
                        type="submit"
                        variant="default"
                        className="secondary-button"
                        disabled={demoMode || busy}
                    >
                        {editing ? "Save nickname" : "Add user"}
                    </Button>
                </div>
            </form>
            {!removing && <ErrorNotice message={error} />}
            {notice && (
                <p className="settings-saved" role="status">
                    {notice}
                </p>
            )}
            {removing && (
                <Modal
                    title={`Remove ${userLabel(removing)}?`}
                    onClose={() => {
                        if (!busy) {
                            setRemoving(null);
                            setError("");
                        }
                    }}
                    getFallbackFocus={() => identityField.current}
                    initialFocus="[data-cancel]"
                >
                    <p className="muted">
                        They can no longer send files to the bot. Their queued
                        imports stop, and imports already running finish.
                        {users?.length === 1 &&
                            " No one can send files until you add someone else."}
                    </p>
                    <ErrorNotice message={error} />
                    <div className="dialog-actions">
                        <button
                            type="button"
                            className="secondary-button"
                            data-cancel
                            disabled={busy}
                            onClick={() => setRemoving(null)}
                        >
                            Cancel
                        </button>
                        <button
                            type="button"
                            className="danger-button"
                            disabled={busy}
                            onClick={() =>
                                void change(
                                    () => api.removeAllowedUser(removing.id),
                                    `Removed ${userLabel(removing)}.`,
                                )
                            }
                        >
                            {busy ? "Removing…" : "Remove"}
                        </button>
                    </div>
                </Modal>
            )}
        </SettingsCard>
    );
}

import { useRef, useState, type FormEvent } from "react";
import { Button, Paper, TextInput } from "@mantine/core";
import { Pencil, UserRound, Users, X } from "lucide-react";
import {
    api,
    errorMessage,
    type AllowedUser,
    type BotUploadSettings,
} from "../../shared/api";
import { ErrorNotice, Modal } from "../../shared/components";
import { parseUserId, userLabel } from "./allowedUsers";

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
        <Paper
            component="section"
            id="allowed-users"
            className="settings-section preference-section"
            aria-labelledby="allowed-users-heading"
        >
            <div className="preference-heading" data-hue="teal">
                <Users size={18} aria-hidden="true" />
                <div>
                    <h2 id="allowed-users-heading">Allowed users</h2>
                    <p className="settings-help">
                        Only these people can send files to your bot. Changes
                        apply to their next message.
                    </p>
                </div>
            </div>
            {users === null ? (
                <p className="settings-help">
                    Telegram user IDs and nicknames are hidden in the public
                    demo.
                </p>
            ) : (
                <>
                    {users.length > 0 ? (
                        <ul className="allowed-user-list">
                            {users.map((user) => (
                                <li key={user.id}>
                                    <UserRound size={18} aria-hidden="true" />
                                    <span className="allowed-user-name">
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
                        <p className="allowed-user-empty">
                            <strong>No one can send files yet.</strong> Send
                            your bot any message. It replies with your Telegram
                            user ID, which you can add here.
                        </p>
                    )}
                    {!settings.allowed_users_saved && users.length > 0 && (
                        <p className="settings-help">
                            This list comes from <code>TELEGRAM_ADMIN_IDS</code>
                            . After your first change here, TGDrive uses the
                            list on this page instead.
                        </p>
                    )}
                    <form
                        className="allowed-user-form"
                        aria-label={
                            editing ? "Edit nickname" : "Add an allowed user"
                        }
                        noValidate
                        onSubmit={(event) => void submit(event)}
                    >
                        <TextInput
                            ref={identityField}
                            label="Telegram user ID"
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
                        <TextInput
                            ref={nameField}
                            label="Nickname (optional)"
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
                        <div className="upload-settings-actions">
                            <Button
                                type="submit"
                                className="secondary-button"
                                disabled={demoMode || busy}
                            >
                                {editing ? "Save nickname" : "Add user"}
                            </Button>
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
                        </div>
                    </form>
                    {users.length > 0 && (
                        <p className="settings-help">
                            To find someone’s ID, ask them to send the bot a
                            message. It replies with their ID.
                        </p>
                    )}
                </>
            )}
            {!removing && <ErrorNotice message={error} />}
            {notice && <p role="status">{notice}</p>}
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
        </Paper>
    );
}

import { useRef, useState, type FormEvent } from "react";
import { Button, PasswordInput, Switch } from "@mantine/core";
import { Bot, Check, Pencil } from "lucide-react";
import { api, ApiError, errorMessage } from "../../shared/api";
import { ErrorNotice, Modal, Spinner } from "../../shared/components";
import SettingHelp from "../../shared/SettingHelp";
import type { MainBotUpdate, ManagementSettings } from "../../shared/types";
import { botTokenError, mainBotLabel, mainBotName } from "./mainBot";

export default function MainBotCard({
    settings,
    disabled,
    demoMode,
    onEditing,
    onSaved,
    onReload,
}: {
    settings: ManagementSettings;
    /** Another connection is being edited. */
    disabled: boolean;
    demoMode: boolean;
    onEditing: (editing: boolean) => void;
    onSaved: (value: ManagementSettings) => void;
    onReload: () => Promise<unknown>;
}) {
    const [editing, setEditing] = useState(false);
    const [token, setToken] = useState("");
    const [tokenError, setTokenError] = useState("");
    const [error, setError] = useState("");
    const [notice, setNotice] = useState("");
    const [saving, setSaving] = useState<MainBotUpdate | null>(null);
    /** A change waiting for the owner to agree that imports are cancelled. */
    const [confirming, setConfirming] = useState<MainBotUpdate | null>(null);
    const field = useRef<HTMLInputElement>(null);
    const opener = useRef<HTMLButtonElement>(null);
    const toggle = useRef<HTMLInputElement>(null);
    const bot = settings.main_bot;
    const configured = bot.state !== "not_configured";

    const edit = (open: boolean) => {
        setEditing(open);
        onEditing(open);
        setToken("");
        setTokenError("");
        setError("");
        if (open) setNotice("");
        else opener.current?.focus();
    };
    const apply = async (change: MainBotUpdate, cancelImports = 0) => {
        setSaving(change);
        setError("");
        setNotice("");
        try {
            const value = await api.saveSettings({
                expected_revision: settings.revision,
                main_bot: { ...change, cancel_imports: cancelImports },
            });
            onSaved(value);
            setConfirming(null);
            if (change.credential) {
                edit(false);
                setNotice(
                    value.main_bot.state === "off"
                        ? "Main Bot verified and saved. It is still off."
                        : "Main Bot verified and saved.",
                );
            } else
                setNotice(`Main Bot turned ${change.enabled ? "on" : "off"}.`);
        } catch (cause) {
            const code = cause instanceof ApiError ? cause.code : "";
            if (code === "MAIN_BOT_IMPORTS_PENDING") {
                await onReload();
                setConfirming(change);
            } else if (code === "SETTINGS_CONFLICT") {
                await onReload();
                setConfirming(null);
                setError(
                    "Connection settings changed elsewhere. They are up to date now, so you can try again.",
                );
            } else {
                setConfirming(null);
                setError(errorMessage(cause));
            }
        } finally {
            setSaving(null);
        }
    };
    const save = (event: FormEvent) => {
        event.preventDefault();
        if (demoMode || saving) return;
        const problem = botTokenError(token);
        if (problem) {
            setTokenError(problem);
            field.current?.focus();
            return;
        }
        void apply({ credential: token.trim() });
    };
    const switching = saving?.enabled;
    const pending = bot.pending_imports;
    const imports = `${pending} pending ${pending === 1 ? "import" : "imports"}`;
    return (
        <section
            id="main-bot"
            className="settings-section"
            aria-labelledby="main-bot-heading"
        >
            <div className="settings-section-title">
                <div>
                    <div className="connection-clients-heading">
                        <h2 id="main-bot-heading">Main Bot</h2>
                        <SettingHelp label="Main Bot">
                            <p>
                                The bot you chat with in Telegram. Files that
                                allowed users send it are saved to this drive.
                                It needs the same storage channel permissions as
                                a Storage Bot: Post Messages and Delete
                                Messages.
                            </p>
                        </SettingHelp>
                    </div>
                    <p>
                        Files sent to this bot are saved to your drive.{" "}
                        <a
                            className="inline-link"
                            href="/?view=settings&section=bot-imports"
                        >
                            Bot import settings
                        </a>
                    </p>
                </div>
            </div>
            <ul className="managed-client-list" aria-label="Main Bot">
                <li className={editing ? "is-editing" : ""}>
                    <div className="managed-client-row">
                        <span className="managed-client-icon">
                            <Bot size={20} aria-hidden="true" />
                        </span>
                        <div className="managed-client-info">
                            <strong>
                                {configured
                                    ? mainBotName(bot)
                                    : "No Main Bot yet"}
                            </strong>
                            {bot.error && (
                                <p className="connection-row-error">
                                    {bot.error}
                                </p>
                            )}
                            <span className="managed-client-meta">
                                {bot.username && (
                                    <span className="managed-client-handle">
                                        @{bot.username}
                                    </span>
                                )}{" "}
                                {bot.storage_client_id && (
                                    <span className="managed-client-role">
                                        Also a Storage Bot
                                    </span>
                                )}
                                {!configured &&
                                    "Add a bot token to send files from Telegram."}
                            </span>
                        </div>
                        <div className="managed-client-state">
                            <span
                                className={
                                    "client-health" +
                                    (bot.state === "connected" && !bot.checking
                                        ? " is-connected"
                                        : "")
                                }
                            >
                                <span aria-hidden="true" />
                                {switching === undefined
                                    ? mainBotLabel(bot)
                                    : switching
                                      ? "Turning on…"
                                      : "Turning off…"}
                            </span>
                        </div>
                        <button
                            ref={opener}
                            type="button"
                            className="text-button"
                            aria-expanded={editing}
                            // Stays enabled while saving, so it can take focus back.
                            disabled={demoMode || disabled}
                            onClick={() => {
                                if (!saving) edit(!editing);
                            }}
                        >
                            <Pencil size={16} aria-hidden="true" />
                            <span>
                                {configured ? "Change token" : "Add token"}
                            </span>
                        </button>
                    </div>
                    {configured && (
                        <div className="main-bot-switch">
                            <Switch
                                ref={toggle}
                                label="Receive files in Telegram"
                                onLabel="ON"
                                offLabel="OFF"
                                checked={switching ?? bot.state !== "off"}
                                disabled={demoMode || disabled || editing}
                                onChange={(event) => {
                                    if (!saving)
                                        void apply({
                                            enabled:
                                                event.currentTarget.checked,
                                        });
                                }}
                            />
                            {bot.state === "off" && (
                                <p className="management-caption">
                                    Files sent to the bot while it is off are
                                    not saved.
                                </p>
                            )}
                        </div>
                    )}
                    {editing && (
                        <form
                            className="connection-editor"
                            aria-label="Main Bot token"
                            noValidate
                            onSubmit={save}
                        >
                            <PasswordInput
                                ref={field}
                                className="management-bot-token"
                                label={
                                    configured ? "New bot token" : "Bot token"
                                }
                                description="Paste the token from BotFather. TGDrive checks the bot and its channel permissions before saving."
                                autoComplete="new-password"
                                data-autofocus
                                autoFocus
                                maxLength={256}
                                value={token}
                                readOnly={Boolean(saving)}
                                error={
                                    tokenError && (
                                        <span role="alert">{tokenError}</span>
                                    )
                                }
                                onChange={(event) => {
                                    setToken(event.currentTarget.value);
                                    setTokenError("");
                                }}
                            />
                            {bot.storage_client_id && (
                                <p className="management-caption">
                                    This bot is also a Storage Bot. A new token
                                    for the same bot updates both.
                                </p>
                            )}
                            {configured && !bot.saved && (
                                <p className="management-caption">
                                    The current token comes from{" "}
                                    <code>MAIN_BOT_TOKEN</code>. After you save
                                    one here, TGDrive uses the saved token
                                    instead.
                                </p>
                            )}
                            <ErrorNotice message={error} />
                            <div className="management-actions main-bot-actions">
                                <Button
                                    type="submit"
                                    className="primary-button"
                                    disabled={Boolean(saving)}
                                    leftSection={
                                        saving ? (
                                            <Spinner />
                                        ) : (
                                            <Check size={17} />
                                        )
                                    }
                                >
                                    {saving ? "Verifying…" : "Verify and Save"}
                                </Button>
                                <Button
                                    variant="default"
                                    className="secondary-button"
                                    disabled={Boolean(saving)}
                                    onClick={() => edit(false)}
                                >
                                    Cancel
                                </Button>
                            </div>
                        </form>
                    )}
                </li>
            </ul>
            {!editing && <ErrorNotice message={error} />}
            {confirming && (
                <Modal
                    title={
                        confirming.credential
                            ? "Switch to a different bot?"
                            : "Turn off the Main Bot?"
                    }
                    onClose={() => {
                        if (!saving) setConfirming(null);
                    }}
                    getFallbackFocus={() =>
                        confirming.credential ? field.current : toggle.current
                    }
                    initialFocus="[data-cancel]"
                >
                    <p className="muted">
                        {pending
                            ? `This cancels ${imports}, because only the current bot can read the files it received. Files already saved stay in your drive.`
                            : "The pending imports have finished, so nothing will be cancelled."}
                    </p>
                    <div className="dialog-actions">
                        <button
                            type="button"
                            className="secondary-button"
                            data-cancel
                            disabled={Boolean(saving)}
                            onClick={() => setConfirming(null)}
                        >
                            Keep Current Bot
                        </button>
                        <button
                            type="button"
                            className="danger-button"
                            disabled={Boolean(saving)}
                            onClick={() => void apply(confirming, pending)}
                        >
                            {saving
                                ? "Cancelling imports…"
                                : confirming.credential
                                  ? "Switch Bot"
                                  : "Turn Off"}
                        </button>
                    </div>
                </Modal>
            )}
            {notice && (
                <p role="status" className="management-caption">
                    {notice}
                </p>
            )}
        </section>
    );
}

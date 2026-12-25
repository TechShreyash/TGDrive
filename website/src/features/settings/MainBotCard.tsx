import { useRef, useState, type FormEvent } from "react";
import { Button, PasswordInput } from "@mantine/core";
import { Bot, Check, Pencil } from "lucide-react";
import { api, ApiError, errorMessage } from "../../shared/api";
import { ErrorNotice, Spinner } from "../../shared/components";
import SettingHelp from "../../shared/SettingHelp";
import type { ManagementSettings } from "../../shared/types";
import { botTokenError, mainBotLabel, mainBotName } from "./mainBot";

export default function MainBotCard({
    settings,
    disabled,
    demoMode,
    onEditing,
    onSaved,
    onConflict,
}: {
    settings: ManagementSettings;
    /** Another connection is being edited. */
    disabled: boolean;
    demoMode: boolean;
    onEditing: (editing: boolean) => void;
    onSaved: (value: ManagementSettings) => void;
    onConflict: () => Promise<unknown>;
}) {
    const [editing, setEditing] = useState(false);
    const [token, setToken] = useState("");
    const [tokenError, setTokenError] = useState("");
    const [error, setError] = useState("");
    const [notice, setNotice] = useState("");
    const [saving, setSaving] = useState(false);
    const field = useRef<HTMLInputElement>(null);
    const opener = useRef<HTMLButtonElement>(null);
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
    const save = async (event: FormEvent) => {
        event.preventDefault();
        if (demoMode || saving) return;
        const problem = botTokenError(token);
        if (problem) {
            setTokenError(problem);
            field.current?.focus();
            return;
        }
        setSaving(true);
        setError("");
        try {
            const value = await api.saveSettings({
                expected_revision: settings.revision,
                main_bot: { credential: token.trim() },
            });
            onSaved(value);
            edit(false);
            setNotice("Main Bot verified and saved.");
        } catch (cause) {
            if (
                cause instanceof ApiError &&
                cause.code === "SETTINGS_CONFLICT"
            ) {
                await onConflict();
                setError(
                    "Connection settings changed elsewhere. They are up to date now, so you can save again.",
                );
            } else setError(errorMessage(cause));
        } finally {
            setSaving(false);
        }
    };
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
                                {mainBotLabel(bot)}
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
                    {editing && (
                        <form
                            className="connection-editor"
                            aria-label="Main Bot token"
                            noValidate
                            onSubmit={(event) => void save(event)}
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
                                readOnly={saving}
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
                                    disabled={saving}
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
                                    disabled={saving}
                                    onClick={() => edit(false)}
                                >
                                    Cancel
                                </Button>
                            </div>
                        </form>
                    )}
                </li>
            </ul>
            {notice && (
                <p role="status" className="management-caption">
                    {notice}
                </p>
            )}
        </section>
    );
}

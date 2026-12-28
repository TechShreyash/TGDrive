import { useCallback, useEffect, useId, useRef, useState } from "react";
import { Button, Paper, Switch, TextInput } from "@mantine/core";
import { Check, Copy, ExternalLink, KeyRound, Laptop, X } from "lucide-react";
import {
    api,
    errorMessage,
    type AppPassword,
    type WebDavSettings as Settings,
} from "../../shared/api";
import { copyText } from "../../shared/clipboard";
import { ErrorNotice, Modal, Spinner } from "../../shared/components";
import { formatDate, formatTimestamp } from "../../shared/types";
import "./BotModeSettings.css";
import "./WebDavSettings.css";

const GUIDE =
    "https://github.com/TechShreyash/TGDrive/blob/main/docs/guides/webdav.md";
/** TGDrive accepts any user name; programs insist on having one. */
export const WEBDAV_USER = "tgdrive";

export function webDavAddress(origin = window.location.origin) {
    return origin + "/dav/";
}

export function passwordDetails(password: AppPassword) {
    return [
        password.read_only ? "Read-only" : "Read and change",
        `Created ${formatDate(password.created_at)}`,
        password.last_used_at
            ? `Last used ${formatTimestamp(password.last_used_at)}`
            : "Never used",
    ].join(" · ");
}

export function CopyField({ label, value }: { label: string; value: string }) {
    const id = useId();
    const field = useRef<HTMLInputElement>(null);
    const [state, setState] = useState<"" | "copied" | "failed">("");
    const copy = async () => {
        if (await copyText(value)) {
            setState("copied");
            return;
        }
        setState("failed");
        field.current?.select();
    };
    return (
        <div className="webdav-field">
            <label htmlFor={id}>{label}</label>
            <div>
                <input
                    ref={field}
                    id={id}
                    readOnly
                    value={value}
                    onFocus={(event) => event.target.select()}
                />
                <button
                    type="button"
                    className="icon-button"
                    aria-label={`Copy ${label.toLowerCase()}`}
                    onClick={() => void copy()}
                >
                    {state === "copied" ? (
                        <Check size={16} aria-hidden="true" />
                    ) : (
                        <Copy size={16} aria-hidden="true" />
                    )}
                </button>
            </div>
            <span className="sr-only" role="status">
                {state === "copied"
                    ? `${label} copied.`
                    : state === "failed"
                      ? "Could not copy. The text is selected, so you can copy it yourself."
                      : ""}
            </span>
        </div>
    );
}

/** What a program asks for when it connects. */
function Connection() {
    return (
        <>
            <CopyField label="Address" value={webDavAddress()} />
            <CopyField label="User name" value={WEBDAV_USER} />
        </>
    );
}

export function AppPasswordList({
    passwords,
    disabled,
    onRevoke,
}: {
    passwords: AppPassword[];
    disabled: boolean;
    onRevoke: (password: AppPassword) => void;
}) {
    if (!passwords.length)
        return (
            <p className="allowed-user-empty">
                <strong>No app passwords yet.</strong> Create one for each
                computer or program, so you can revoke it alone. Your website
                password does not work here.
            </p>
        );
    return (
        <ul className="allowed-user-list">
            {passwords.map((password) => (
                <li key={password.id}>
                    <KeyRound size={18} aria-hidden="true" />
                    <span className="allowed-user-name">
                        <strong>{password.name}</strong>
                        <span>{passwordDetails(password)}</span>
                    </span>
                    <button
                        type="button"
                        className="icon-button"
                        aria-label={`Revoke ${password.name}`}
                        disabled={disabled}
                        onClick={() => onRevoke(password)}
                    >
                        <X size={16} aria-hidden="true" />
                    </button>
                </li>
            ))}
        </ul>
    );
}

export default function WebDavSettings({
    demoMode = false,
}: {
    demoMode?: boolean;
}) {
    const [saved, setSaved] = useState<Settings | null>(null);
    const [loading, setLoading] = useState(true);
    const [busy, setBusy] = useState(false);
    const [name, setName] = useState("");
    const [nameError, setNameError] = useState("");
    const [readOnly, setReadOnly] = useState(false);
    const [created, setCreated] = useState<{
        name: string;
        password: string;
    } | null>(null);
    const [revoking, setRevoking] = useState<AppPassword | null>(null);
    const [error, setError] = useState("");
    const [notice, setNotice] = useState("");
    const nameField = useRef<HTMLInputElement>(null);

    const load = useCallback(async (signal?: AbortSignal) => {
        setLoading(true);
        setError("");
        try {
            const value = await api.webDavSettings(signal);
            if (!signal?.aborted) setSaved(value);
        } catch (cause) {
            if (!signal?.aborted) setError(errorMessage(cause));
        } finally {
            if (!signal?.aborted) setLoading(false);
        }
    }, []);
    useEffect(() => {
        const controller = new AbortController();
        void load(controller.signal);
        return () => controller.abort();
    }, [load]);

    const change = async (action: () => Promise<Settings>, done: string) => {
        setBusy(true);
        setError("");
        setNotice("");
        try {
            setSaved(await action());
            setRevoking(null);
            setNotice(done);
        } catch (cause) {
            setError(errorMessage(cause));
        } finally {
            setBusy(false);
        }
    };
    const create = () => {
        const wanted = name.trim();
        if (!wanted) {
            setNameError("Enter a name, such as the computer you will use.");
            nameField.current?.focus();
            return;
        }
        void change(async () => {
            const { password, ...settings } = await api.createAppPassword(
                wanted,
                readOnly,
            );
            setCreated({ name: wanted, password });
            setName("");
            setReadOnly(false);
            return settings;
        }, "");
    };
    const available = saved?.available && !demoMode;
    return (
        <Paper
            component="section"
            id="webdav"
            className="settings-section preference-section"
            aria-labelledby="webdav-heading"
        >
            <div className="preference-heading" data-hue="blue">
                <Laptop size={18} aria-hidden="true" />
                <div>
                    <h2 id="webdav-heading">WebDAV</h2>
                    <p className="settings-help">
                        Open, copy and sync your files with rclone, Windows
                        Explorer, macOS Finder or a Linux file manager.
                    </p>
                </div>
            </div>
            {loading && !saved ? (
                <p role="status">
                    <Spinner /> Loading WebDAV settings…
                </p>
            ) : !saved ? (
                <Button
                    variant="subtle"
                    className="text-button"
                    onClick={() => void load()}
                >
                    Try Again
                </Button>
            ) : !available ? (
                <p className="settings-help">
                    WebDAV is not available in the public demo.
                </p>
            ) : (
                <>
                    <div className="bot-upload-encrypt">
                        <Switch
                            label="Allow WebDAV connections"
                            onLabel="ON"
                            offLabel="OFF"
                            checked={saved.enabled}
                            disabled={busy}
                            onChange={(event) => {
                                const enabled = event.currentTarget.checked;
                                void change(
                                    () => api.saveWebDavSettings(enabled),
                                    enabled
                                        ? "WebDAV is on."
                                        : "WebDAV is off. Connected programs lost access.",
                                );
                            }}
                        />
                    </div>
                    {saved.enabled && (
                        <div className="webdav-connection">
                            <Connection />
                            {window.location.protocol === "http:" && (
                                <p className="settings-help">
                                    This address is not encrypted. Others on the
                                    network can read the app password and your
                                    files. Use HTTPS outside your home network.
                                </p>
                            )}
                            <a
                                className="inline-link"
                                href={GUIDE}
                                target="_blank"
                                rel="noopener noreferrer"
                            >
                                How to connect <ExternalLink size={14} />
                            </a>
                        </div>
                    )}
                    {(saved.enabled || saved.passwords.length > 0) && (
                        <>
                            <h3 className="webdav-passwords-heading">
                                App passwords
                            </h3>
                            {!saved.enabled && (
                                <p className="settings-help">
                                    These passwords work again when you turn
                                    WebDAV on.
                                </p>
                            )}
                            <AppPasswordList
                                passwords={saved.passwords}
                                disabled={busy}
                                onRevoke={(password) => {
                                    setError("");
                                    setNotice("");
                                    setRevoking(password);
                                }}
                            />
                        </>
                    )}
                    {saved.enabled && (
                        <form
                            className="allowed-user-form"
                            aria-label="Create an app password"
                            noValidate
                            onSubmit={(event) => {
                                event.preventDefault();
                                if (!busy) create();
                            }}
                        >
                            <TextInput
                                ref={nameField}
                                label="Name"
                                placeholder="Laptop"
                                autoComplete="off"
                                maxLength={64}
                                value={name}
                                // Disabling a focused field would drop its focus.
                                readOnly={busy}
                                error={
                                    nameError && (
                                        <span role="alert">{nameError}</span>
                                    )
                                }
                                onChange={(event) => {
                                    setName(event.currentTarget.value);
                                    setNameError("");
                                    setNotice("");
                                }}
                            />
                            <Switch
                                className="webdav-read-only"
                                label="Read-only"
                                description="Can open and copy files, but not change them."
                                checked={readOnly}
                                disabled={busy}
                                onChange={(event) =>
                                    setReadOnly(event.currentTarget.checked)
                                }
                            />
                            <div className="upload-settings-actions">
                                <Button
                                    type="submit"
                                    className="secondary-button"
                                    disabled={busy}
                                >
                                    Create app password
                                </Button>
                            </div>
                        </form>
                    )}
                </>
            )}
            {!revoking && <ErrorNotice message={error} />}
            {notice && <p role="status">{notice}</p>}
            {created && (
                <Modal
                    title="Copy your app password"
                    onClose={() => setCreated(null)}
                    getFallbackFocus={() => nameField.current}
                    initialFocus="#webdav-password-done"
                >
                    <p className="muted">
                        Enter this in the program on “{created.name}”. TGDrive
                        shows the password only once. If you lose it, revoke it
                        and create another.
                    </p>
                    <Connection />
                    <CopyField label="App password" value={created.password} />
                    <div className="dialog-actions">
                        <button
                            type="button"
                            id="webdav-password-done"
                            className="primary-button"
                            onClick={() => setCreated(null)}
                        >
                            Done
                        </button>
                    </div>
                </Modal>
            )}
            {revoking && (
                <Modal
                    title={`Revoke ${revoking.name}?`}
                    onClose={() => {
                        if (!busy) {
                            setRevoking(null);
                            setError("");
                        }
                    }}
                    getFallbackFocus={() => nameField.current}
                    initialFocus="[data-cancel]"
                >
                    <p className="muted">
                        Programs that use this password lose access at once.
                        Files that they already sent stay in your drive.
                    </p>
                    <ErrorNotice message={error} />
                    <div className="dialog-actions">
                        <button
                            type="button"
                            className="secondary-button"
                            data-cancel
                            disabled={busy}
                            onClick={() => {
                                setRevoking(null);
                                setError("");
                            }}
                        >
                            Cancel
                        </button>
                        <button
                            type="button"
                            className="danger-button"
                            disabled={busy}
                            onClick={() =>
                                void change(
                                    () => api.revokeAppPassword(revoking.id),
                                    `Revoked ${revoking.name}.`,
                                )
                            }
                        >
                            {busy ? "Revoking…" : "Revoke"}
                        </button>
                    </div>
                </Modal>
            )}
        </Paper>
    );
}

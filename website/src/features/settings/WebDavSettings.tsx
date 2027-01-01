import { useCallback, useEffect, useId, useRef, useState } from "react";
import { Button, TextInput } from "@mantine/core";
import {
    Check,
    Copy,
    ExternalLink,
    KeyRound,
    Laptop,
    Plug,
    X,
} from "lucide-react";
import {
    api,
    errorMessage,
    type AppPassword,
    type WebDavSettings as Settings,
} from "../../shared/api";
import { copyText } from "../../shared/clipboard";
import { ErrorNotice, Modal, Spinner } from "../../shared/components";
import { formatDate, formatTimestamp } from "../../shared/types";
import FolderPicker from "./FolderPicker";
import { SettingRow, SettingsCard, SettingSwitch } from "./SettingsCard";

const GUIDE =
    "https://github.com/TechShreyash/TGDrive/blob/main/docs/guides/webdav.md";
/** TGDrive accepts any user name; programs insist on having one. */
export const WEBDAV_USER = "tgdrive";

export function webDavAddress(origin = window.location.origin) {
    return origin + "/dav/";
}

export function passwordFolderText(password: AppPassword) {
    if (password.folder_status === "trashed")
        return "Folder in Trash (access blocked)";
    if (password.folder_status === "deleted")
        return "Folder deleted (access blocked)";
    if (password.folder_id) return password.folder_label || "Selected folder";
    return "Entire drive";
}

export function passwordDetails(password: AppPassword) {
    return [
        passwordFolderText(password),
        password.read_only ? "Read-only" : "Read and change",
        `Created ${formatDate(password.created_at)}`,
        password.last_used_at
            ? `Last used ${formatTimestamp(password.last_used_at)}`
            : "Never used",
    ].join(" · ");
}

function CopyValue({
    id,
    label,
    value,
    disabled,
}: {
    id: string;
    label: string;
    value: string;
    disabled?: boolean;
}) {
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
        <>
            <div className="webdav-value">
                <input
                    ref={field}
                    id={id}
                    readOnly
                    disabled={disabled}
                    value={value}
                    onFocus={(event) => event.target.select()}
                />
                <button
                    type="button"
                    className="icon-button"
                    aria-label={`Copy ${label.toLowerCase()}`}
                    disabled={disabled}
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
        </>
    );
}

export function CopyField({ label, value }: { label: string; value: string }) {
    const id = useId();
    return (
        <div className="webdav-field">
            <label htmlFor={id}>{label}</label>
            <CopyValue id={id} label={label} value={value} />
        </div>
    );
}

function CopyRow({
    label,
    value,
    disabled,
}: {
    label: string;
    value: string;
    disabled: boolean;
}) {
    const id = useId();
    return (
        <SettingRow label={label} labelFor={id} wide>
            <CopyValue
                id={id}
                label={label}
                value={value}
                disabled={disabled}
            />
        </SettingRow>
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
            <p className="settings-empty">
                <strong>No app passwords yet.</strong> Create one to connect.
                Your website password does not work here.
            </p>
        );
    return (
        <ul className="settings-list">
            {passwords.map((password) => (
                <li key={password.id}>
                    <KeyRound size={18} aria-hidden="true" />
                    <span className="settings-list-text">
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
    const [folder, setFolder] = useState<{ id: string | null; label: string }>({
        id: null,
        label: "Entire drive",
    });
    const [pickingFolder, setPickingFolder] = useState(false);
    const [created, setCreated] = useState<{
        name: string;
        password: string;
        folderLabel: string | null;
    } | null>(null);
    const [revoking, setRevoking] = useState<AppPassword | null>(null);
    const [error, setError] = useState("");
    const [notice, setNotice] = useState("");
    /** Shows the result beside the control that was used. */
    const [aboutPasswords, setAboutPasswords] = useState(false);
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

    const change = async (
        action: () => Promise<Settings>,
        done: string,
        passwords = true,
    ) => {
        setAboutPasswords(passwords);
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
                folder.id,
            );
            setCreated({
                name: wanted,
                password,
                folderLabel: folder.id ? folder.label : null,
            });
            setName("");
            setReadOnly(false);
            setFolder({ id: null, label: "Entire drive" });
            return settings;
        }, "");
    };
    // Visitors of a demo see every control, but only its owner can use them.
    const locked = demoMode || saved?.available === false;
    const disabled = busy || locked;
    const feedback = (
        <>
            {!revoking && <ErrorNotice message={error} />}
            {notice && (
                <p className="settings-saved" role="status">
                    {notice}
                </p>
            )}
        </>
    );
    return (
        <section id="webdav" className="settings-stack" aria-label="WebDAV">
            <SettingsCard
                title="WebDAV"
                icon={Laptop}
                description="Works with Windows Explorer, macOS Finder, Linux file managers and rclone."
            >
                {loading && !saved ? (
                    <p role="status">
                        <Spinner /> Loading WebDAV settings…
                    </p>
                ) : !saved ? (
                    <Button
                        variant="default"
                        className="secondary-button"
                        onClick={() => void load()}
                    >
                        Try Again
                    </Button>
                ) : (
                    <SettingSwitch
                        label="Allow WebDAV connections"
                        description={
                            locked
                                ? "Only the owner of this demo can connect."
                                : saved.enabled
                                  ? "Programs can connect with an app password."
                                  : "Turn this on to get an address for your programs."
                        }
                        checked={saved.enabled}
                        disabled={disabled}
                        onChange={(enabled) =>
                            void change(
                                () => api.saveWebDavSettings(enabled),
                                enabled
                                    ? "WebDAV is on."
                                    : "WebDAV is off. Connected programs lost access.",
                                false,
                            )
                        }
                    />
                )}
                {!aboutPasswords && feedback}
            </SettingsCard>
            {saved && (saved.enabled || locked) && (
                <SettingsCard
                    title="Connection"
                    icon={Plug}
                    description="Enter these in the program that you connect."
                    link={
                        <a
                            className="settings-link"
                            href={GUIDE}
                            target="_blank"
                            rel="noopener noreferrer"
                        >
                            How to connect{" "}
                            <ExternalLink size={14} aria-hidden="true" />
                        </a>
                    }
                >
                    <CopyRow
                        label="Address"
                        value={webDavAddress()}
                        disabled={locked}
                    />
                    <CopyRow
                        label="User name"
                        value={WEBDAV_USER}
                        disabled={locked}
                    />
                    {!locked && window.location.protocol === "http:" && (
                        <p className="settings-warning">
                            This address is not encrypted. Others on the network
                            can read the app password and your files. Use HTTPS
                            outside your home network.
                        </p>
                    )}
                </SettingsCard>
            )}
            {saved &&
                (saved.enabled || locked || saved.passwords.length > 0) && (
                    <SettingsCard
                        title="App passwords"
                        icon={KeyRound}
                        description={
                            saved.enabled || locked
                                ? "One for each computer or program, so you can revoke it alone."
                                : "These work again when you turn WebDAV on."
                        }
                    >
                        {locked ? (
                            <p className="settings-empty">
                                The owner’s app passwords are hidden in the
                                public demo.
                            </p>
                        ) : (
                            <AppPasswordList
                                passwords={saved.passwords}
                                disabled={busy}
                                onRevoke={(password) => {
                                    setError("");
                                    setNotice("");
                                    setRevoking(password);
                                }}
                            />
                        )}
                        {(saved.enabled || locked) && (
                            <form
                                className="settings-form"
                                aria-label="Create an app password"
                                noValidate
                                onSubmit={(event) => {
                                    event.preventDefault();
                                    if (!disabled) create();
                                }}
                            >
                                <SettingRow
                                    label="Name"
                                    labelFor="webdav-password-name"
                                    description="The computer or program that will use it."
                                >
                                    <TextInput
                                        ref={nameField}
                                        id="webdav-password-name"
                                        placeholder="Laptop"
                                        autoComplete="off"
                                        maxLength={64}
                                        value={name}
                                        // Disabling a focused field would drop its focus.
                                        readOnly={busy}
                                        disabled={locked}
                                        error={
                                            nameError && (
                                                <span role="alert">
                                                    {nameError}
                                                </span>
                                            )
                                        }
                                        onChange={(event) => {
                                            setName(event.currentTarget.value);
                                            setNameError("");
                                            setNotice("");
                                        }}
                                    />
                                </SettingRow>
                                <SettingSwitch
                                    label="Read-only"
                                    description="Can open and copy files, but not change them."
                                    checked={readOnly}
                                    disabled={disabled}
                                    onChange={setReadOnly}
                                />
                                <SettingRow
                                    label="Folder"
                                    description={
                                        folder.id
                                            ? `Only ${folder.label} and its subfolders will be visible as /dav/.`
                                            : "Access the entire drive."
                                    }
                                >
                                    <div className="settings-inline-actions">
                                        <span className="settings-value">
                                            {folder.label}
                                        </span>
                                        {folder.id && (
                                            <Button
                                                type="button"
                                                variant="subtle"
                                                disabled={disabled}
                                                onClick={() =>
                                                    setFolder({
                                                        id: null,
                                                        label: "Entire drive",
                                                    })
                                                }
                                            >
                                                Entire drive
                                            </Button>
                                        )}
                                        <Button
                                            type="button"
                                            variant="default"
                                            className="secondary-button"
                                            disabled={disabled}
                                            onClick={() =>
                                                setPickingFolder(true)
                                            }
                                        >
                                            Choose folder
                                        </Button>
                                    </div>
                                </SettingRow>
                                <div className="settings-form-actions">
                                    <Button
                                        type="submit"
                                        variant="default"
                                        className="secondary-button"
                                        disabled={disabled}
                                    >
                                        Create app password
                                    </Button>
                                </div>
                            </form>
                        )}
                        {aboutPasswords && feedback}
                    </SettingsCard>
                )}
            {pickingFolder && (
                <FolderPicker
                    title="Choose WebDAV folder"
                    description="Open a folder, then choose Use this folder. This app password will only see that folder as /dav/."
                    breadcrumbLabel="WebDAV folder breadcrumb"
                    rootLabel="Entire drive"
                    busy={busy}
                    error=""
                    onSave={(selectedPath, selectedLabel) => {
                        const id =
                            selectedPath === "/"
                                ? null
                                : selectedPath.replace(/^\/+/, "");
                        setFolder({
                            id,
                            label: id ? selectedLabel : "Entire drive",
                        });
                        setPickingFolder(false);
                    }}
                    onClose={() => setPickingFolder(false)}
                />
            )}
            {created && (
                <Modal
                    title="Copy your app password"
                    onClose={() => setCreated(null)}
                    getFallbackFocus={() => nameField.current}
                    initialFocus="#webdav-password-done"
                >
                    <p className="muted">
                        Enter this in the program on “{created.name}”.
                        {created.folderLabel
                            ? ` It opens only “${created.folderLabel}” as /dav/.`
                            : ""}{" "}
                        TGDrive shows the password only once. If you lose it,
                        revoke it and create another.
                    </p>
                    <CopyField label="Address" value={webDavAddress()} />
                    <CopyField label="User name" value={WEBDAV_USER} />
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
        </section>
    );
}

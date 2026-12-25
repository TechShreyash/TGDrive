import { useCallback, useEffect, useState } from "react";
import { Button, Paper, Switch } from "@mantine/core";
import { Bot, ChevronRight, Folder } from "lucide-react";
import { api, errorMessage, type BotUploadSettings } from "../../shared/api";
import { ErrorNotice, Modal, Spinner } from "../../shared/components";
import InlineNewFolder, {
    createdFolderCrumb,
} from "../../shared/InlineNewFolder";
import { itemPath, type DriveItem } from "../../shared/types";
import SettingHelp from "../../shared/SettingHelp";
import {
    useManualRefresh,
    type RefreshNotice,
} from "../../shared/useManualRefresh";
import AllowedUsers from "./AllowedUsers";
import { CONNECTIONS_URL, mainBotLabel, mainBotName } from "./mainBot";
import "./BotModeSettings.css";

export default function BotModeSettings({
    onNotice,
    demoMode = false,
}: { onNotice?: RefreshNotice; demoMode?: boolean } = {}) {
    const [saved, setSaved] = useState<BotUploadSettings | null>(null);
    const [loading, setLoading] = useState(true);
    const [busy, setBusy] = useState(false);
    const [picking, setPicking] = useState(false);
    const [error, setError] = useState("");
    const [notice, setNotice] = useState("");
    const manual = useManualRefresh(onNotice);
    const load = useCallback(async (signal?: AbortSignal, explicit = false) => {
        setLoading(true);
        setError("");
        try {
            const value = await api.botUploadSettings(signal);
            if (signal?.aborted) return false;
            setSaved(value);
            return true;
        } catch (cause) {
            if (!signal?.aborted) setError(errorMessage(cause));
            if (explicit) throw cause;
            return false;
        } finally {
            if (!signal?.aborted) setLoading(false);
        }
    }, []);
    useEffect(() => {
        const controller = new AbortController();
        void load(controller.signal);
        return () => controller.abort();
    }, [load]);
    useEffect(() => {
        if (saved && window.location.hash === "#bot-mode")
            document
                .getElementById("bot-mode")
                ?.scrollIntoView({ block: "start" });
    }, [saved]);
    const save = async (
        change: Parameters<typeof api.saveBotUploadSettings>[0],
    ) => {
        if (demoMode) return;
        setBusy(true);
        setError("");
        setNotice("");
        try {
            setSaved(await api.saveBotUploadSettings(change));
            setPicking(false);
            setNotice(
                ("folder_path" in change
                    ? "Folder saved."
                    : "encrypt" in change
                      ? "Encryption setting saved."
                      : "Temporary copy setting saved.") +
                    " Applies to the next file sent to the bot.",
            );
        } catch (cause) {
            setError(errorMessage(cause));
        } finally {
            setBusy(false);
        }
    };
    return (
        <>
            {saved && (
                <p className="bot-imports-status">
                    <Bot size={16} aria-hidden="true" />
                    <span>
                        Main Bot:{" "}
                        <strong>
                            {saved.main_bot.state === "not_configured"
                                ? mainBotLabel(saved.main_bot)
                                : `${mainBotName(saved.main_bot)} · ${mainBotLabel(saved.main_bot)}`}
                        </strong>
                    </span>
                    <a className="inline-link" href={CONNECTIONS_URL}>
                        {saved.main_bot.state === "not_configured"
                            ? "Set it up in Connections"
                            : "Manage in Connections"}
                    </a>
                </p>
            )}
            {saved && (
                <AllowedUsers
                    settings={saved}
                    demoMode={demoMode}
                    onSaved={setSaved}
                />
            )}
            <Paper
                component="section"
                id="bot-mode"
                className="settings-section preference-section"
                aria-labelledby="bot-mode-heading"
            >
                <div className="preference-heading" data-hue="amber">
                    <Bot size={18} aria-hidden="true" />
                    <div>
                        <h2 id="bot-mode-heading">Folder and encryption</h2>
                        <p className="settings-help">
                            How files sent to the bot are saved. Changes apply
                            to the next file.
                        </p>
                    </div>
                </div>
                {loading ? (
                    <p role="status">
                        <Spinner /> Loading bot settings…
                    </p>
                ) : (
                    saved && (
                        <>
                            <p className="bot-upload-destination">
                                <span>
                                    Folder{" "}
                                    <SettingHelp label="Bot import folder">
                                        <p>
                                            Choose where the next file sent or
                                            forwarded to the bot appears.
                                            Default uses My Files /
                                            TGDriveBotModeFiles, created on the
                                            first import. Existing files stay in
                                            their current folders. Changes save
                                            immediately.
                                        </p>
                                    </SettingHelp>
                                </span>
                                <strong>{saved.folder_label}</strong>
                            </p>
                            {!saved.available && (
                                <ErrorNotice message="This folder is no longer available. Choose another before sending more files to the bot." />
                            )}
                            <div className="upload-settings-actions">
                                <Button
                                    className="secondary-button"
                                    disabled={demoMode || busy}
                                    onClick={() => {
                                        setPicking(true);
                                        setError("");
                                        setNotice("");
                                    }}
                                >
                                    Change folder
                                </Button>
                                <Button
                                    variant="subtle"
                                    className="text-button"
                                    disabled={demoMode || busy}
                                    onClick={() =>
                                        void save({ folder_path: null })
                                    }
                                >
                                    Use default folder
                                </Button>
                            </div>
                            <p className="settings-help">
                                Default: My Files / TGDriveBotModeFiles. Created
                                automatically on the first import. Changes apply
                                without restarting.
                            </p>
                            <div className="bot-upload-encrypt">
                                <Switch
                                    label="Encrypt bot imports"
                                    onLabel="ON"
                                    offLabel="OFF"
                                    checked={saved.encrypt}
                                    disabled={demoMode || busy}
                                    onChange={(event) =>
                                        void save({
                                            encrypt:
                                                event.currentTarget.checked,
                                        })
                                    }
                                />
                                <SettingHelp label="Encrypt bot imports">
                                    <p>
                                        On: TGDrive downloads each file and
                                        uploads it encrypted, which takes longer
                                        and uses server bandwidth. With two or
                                        more accounts connected, it can first
                                        post a temporary unencrypted copy in the
                                        storage channel so they can download it
                                        together. TGDrive deletes that copy
                                        after the import.
                                    </p>
                                    <p>
                                        Off: Telegram copies the file into the
                                        channel without using this server. The
                                        copy stays readable to anyone with
                                        channel access.
                                    </p>
                                </SettingHelp>
                            </div>
                            <div className="bot-upload-encrypt">
                                <Switch
                                    label="Keep unencrypted copies out of the storage channel"
                                    onLabel="ON"
                                    offLabel="OFF"
                                    checked={
                                        saved.encrypt &&
                                        saved.avoid_temporary_copies
                                    }
                                    disabled={
                                        demoMode || busy || !saved.encrypt
                                    }
                                    aria-describedby={
                                        saved.encrypt
                                            ? undefined
                                            : "temporary-copies-unavailable"
                                    }
                                    onChange={(event) =>
                                        void save({
                                            avoid_temporary_copies:
                                                event.currentTarget.checked,
                                        })
                                    }
                                />
                                <SettingHelp label="Unencrypted copies">
                                    <p>
                                        On: only the Main Bot downloads each
                                        file, so no temporary copy is posted.
                                        Large files can take longer to receive.
                                        The encrypted upload still uses every
                                        storage account.
                                    </p>
                                </SettingHelp>
                            </div>
                            {!saved.encrypt && (
                                <p
                                    id="temporary-copies-unavailable"
                                    className="settings-help"
                                >
                                    Turn on encryption to use this. While
                                    encryption is off, every file is stored
                                    unencrypted in the channel.
                                </p>
                            )}
                        </>
                    )
                )}
                {!picking && <ErrorNotice message={error} />}
                {!saved && (!loading || manual.refreshing) && (
                    <Button
                        variant="subtle"
                        disabled={loading || manual.refreshing}
                        aria-busy={manual.refreshing}
                        onClick={() =>
                            void manual.run(
                                (signal) => load(signal, true),
                                "Bot settings refreshed.",
                            )
                        }
                    >
                        {manual.refreshing && <Spinner />}
                        {manual.refreshing ? "Refreshing…" : "Try again"}
                    </Button>
                )}
                {notice && <p role="status">{notice}</p>}
                {picking && (
                    <FolderPicker
                        busy={busy}
                        error={error}
                        onSave={(folder_path) => save({ folder_path })}
                        onClose={() => {
                            if (!busy) setPicking(false);
                        }}
                    />
                )}
            </Paper>
        </>
    );
}

function FolderPicker({
    busy,
    error,
    onSave,
    onClose,
}: {
    busy: boolean;
    error: string;
    onSave: (path: string) => Promise<void>;
    onClose: () => void;
}) {
    const [trail, setTrail] = useState([{ path: "/", name: "My Files" }]);
    const [folders, setFolders] = useState<DriveItem[]>([]);
    const [loading, setLoading] = useState(true);
    const [loadError, setLoadError] = useState("");
    const [retry, setRetry] = useState(0);
    const path = trail[trail.length - 1]?.path ?? "/";
    useEffect(() => {
        const controller = new AbortController();
        setLoading(true);
        setLoadError("");
        setFolders([]);
        void api
            .folders(path, controller.signal)
            .then((result) => {
                if (!controller.signal.aborted)
                    setFolders(
                        result.sort((a, b) => a.name.localeCompare(b.name)),
                    );
            })
            .catch((cause) => {
                if (!controller.signal.aborted)
                    setLoadError(errorMessage(cause));
            })
            .finally(() => {
                if (!controller.signal.aborted) setLoading(false);
            });
        return () => controller.abort();
    }, [path, retry]);
    return (
        <Modal title="Choose bot import folder" onClose={onClose}>
            <p className="muted">
                Open a folder, then choose Use this folder. All bot imports will
                go there.
            </p>
            <nav
                className="move-breadcrumbs"
                aria-label="Bot import folder breadcrumb"
            >
                {trail.map((crumb, index) => (
                    <button
                        type="button"
                        key={crumb.path}
                        className="text-button"
                        disabled={busy}
                        onClick={() => setTrail(trail.slice(0, index + 1))}
                    >
                        {index > 0 && (
                            <ChevronRight size={13} aria-hidden="true" />
                        )}
                        {crumb.name}
                    </button>
                ))}
            </nav>
            <div className="folder-picker" aria-busy={loading}>
                {loading ? (
                    <p role="status">
                        <Spinner /> Loading folders…
                    </p>
                ) : loadError ? (
                    <>
                        <ErrorNotice message={loadError} />
                        <button
                            type="button"
                            className="text-button"
                            onClick={() => setRetry(retry + 1)}
                        >
                            Try again
                        </button>
                    </>
                ) : folders.length ? (
                    folders.map((folder) => (
                        <button
                            type="button"
                            key={folder.id}
                            disabled={busy}
                            onClick={() =>
                                setTrail([
                                    ...trail,
                                    {
                                        path: itemPath(folder),
                                        name: folder.name,
                                    },
                                ])
                            }
                        >
                            <Folder size={19} aria-hidden="true" />
                            <span>{folder.name}</span>
                            <ChevronRight size={16} aria-hidden="true" />
                        </button>
                    ))
                ) : (
                    <p className="muted">
                        No subfolders here. You can use this folder.
                    </p>
                )}
            </div>
            {!loadError && (
                <InlineNewFolder
                    parentPath={path}
                    disabled={busy || loading}
                    onCreated={(created) =>
                        setTrail((current) => [
                            ...current,
                            createdFolderCrumb(created),
                        ])
                    }
                />
            )}
            <ErrorNotice message={error} />
            <div className="dialog-actions">
                <button
                    type="button"
                    className="secondary-button"
                    disabled={busy}
                    onClick={onClose}
                >
                    Cancel
                </button>
                <button
                    type="button"
                    className="primary-button"
                    disabled={busy || loading || Boolean(loadError)}
                    onClick={() => void onSave(path)}
                >
                    {busy ? "Saving…" : "Use this folder"}
                </button>
            </div>
        </Modal>
    );
}

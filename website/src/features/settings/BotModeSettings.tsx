import { useCallback, useEffect, useState } from "react";
import { Button } from "@mantine/core";
import { Bot, ChevronRight, Folder, FolderLock } from "lucide-react";
import { api, errorMessage, type BotUploadSettings } from "../../shared/api";
import { ErrorNotice, Modal, Spinner } from "../../shared/components";
import InlineNewFolder, {
    createdFolderCrumb,
} from "../../shared/InlineNewFolder";
import { itemPath, type DriveItem } from "../../shared/types";
import {
    useManualRefresh,
    type RefreshNotice,
} from "../../shared/useManualRefresh";
import AllowedUsers from "./AllowedUsers";
import { CONNECTIONS_URL, mainBotSummary } from "./mainBot";
import { SettingRow, SettingsCard, SettingSwitch } from "./SettingsCard";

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
    const disabled = demoMode || busy;
    return (
        <div className="settings-stack">
            {saved && (
                <SettingsCard
                    title="Main Bot"
                    icon={Bot}
                    description="The bot that receives the files."
                    className="bot-imports-status"
                >
                    <SettingRow
                        label={mainBotSummary(saved.main_bot)}
                        className="settings-row-buttons"
                    >
                        <a className="settings-link" href={CONNECTIONS_URL}>
                            {saved.main_bot.state === "not_configured"
                                ? "Set it up in Connections"
                                : "Manage in Connections"}
                        </a>
                    </SettingRow>
                </SettingsCard>
            )}
            {saved && (
                <AllowedUsers
                    settings={saved}
                    demoMode={demoMode}
                    onSaved={setSaved}
                />
            )}
            <SettingsCard
                id="bot-mode"
                region
                title="Folder and encryption"
                icon={FolderLock}
                description="Each change saves at once and applies to the next file."
            >
                {loading ? (
                    <p role="status">
                        <Spinner /> Loading bot settings…
                    </p>
                ) : (
                    saved && (
                        <>
                            <SettingRow
                                label="Folder"
                                helpLabel="Bot import folder"
                                help={
                                    <p>
                                        Where the next file sent or forwarded to
                                        the bot appears. The default is My Files
                                        / TGDriveBotModeFiles, created with the
                                        first import. Files that are already in
                                        your drive stay where they are.
                                    </p>
                                }
                                description={saved.folder_label}
                                className="settings-row-buttons bot-upload-destination"
                            >
                                {saved.folder_path !== null && (
                                    <Button
                                        variant="subtle"
                                        className="text-button"
                                        disabled={disabled}
                                        onClick={() =>
                                            void save({ folder_path: null })
                                        }
                                    >
                                        Use default folder
                                    </Button>
                                )}
                                <Button
                                    variant="default"
                                    className="secondary-button"
                                    disabled={disabled}
                                    onClick={() => {
                                        setPicking(true);
                                        setError("");
                                        setNotice("");
                                    }}
                                >
                                    Change folder
                                </Button>
                            </SettingRow>
                            {!saved.available && (
                                <ErrorNotice message="This folder is no longer available. Choose another before sending more files to the bot." />
                            )}
                            <SettingSwitch
                                label="Encrypt bot imports"
                                description={
                                    saved.encrypt
                                        ? "Files are encrypted before they are stored in Telegram."
                                        : "Anyone with access to the storage channel can open the files."
                                }
                                help={
                                    <>
                                        <p>
                                            On: TGDrive downloads each file and
                                            uploads it encrypted, which takes
                                            longer and uses server bandwidth.
                                            With two or more accounts connected,
                                            it can first post a temporary
                                            unencrypted copy in the storage
                                            channel so they can download it
                                            together. TGDrive deletes that copy
                                            after the import.
                                        </p>
                                        <p>
                                            Off: Telegram copies the file into
                                            the channel without using this
                                            server. The copy stays readable to
                                            anyone with channel access.
                                        </p>
                                    </>
                                }
                                checked={saved.encrypt}
                                disabled={disabled}
                                onChange={(encrypt) => void save({ encrypt })}
                            />
                            <SettingSwitch
                                label="Keep unencrypted copies out of the storage channel"
                                helpLabel="Unencrypted copies"
                                description={
                                    saved.encrypt
                                        ? "Slower for large files, because only the Main Bot downloads them."
                                        : "Turn on encryption to use this."
                                }
                                help={
                                    <p>
                                        On: only the Main Bot downloads each
                                        file, so no temporary copy is posted.
                                        The encrypted upload still uses every
                                        storage account.
                                    </p>
                                }
                                checked={
                                    saved.encrypt &&
                                    saved.avoid_temporary_copies
                                }
                                disabled={disabled || !saved.encrypt}
                                onChange={(avoid_temporary_copies) =>
                                    void save({ avoid_temporary_copies })
                                }
                            />
                        </>
                    )
                )}
                {!picking && <ErrorNotice message={error} />}
                {!saved && (!loading || manual.refreshing) && (
                    <Button
                        variant="default"
                        className="secondary-button"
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
                {notice && (
                    <p className="settings-saved" role="status">
                        {notice}
                    </p>
                )}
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
            </SettingsCard>
        </div>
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

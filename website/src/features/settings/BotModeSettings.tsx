import { useCallback, useEffect, useState } from "react";
import { Button } from "@mantine/core";
import { Bot, FolderLock } from "lucide-react";
import { api, errorMessage, type BotUploadSettings } from "../../shared/api";
import { ErrorNotice, Spinner } from "../../shared/components";
import {
    useManualRefresh,
    type RefreshNotice,
} from "../../shared/useManualRefresh";
import AllowedUsers from "./AllowedUsers";
import FolderPicker from "./FolderPicker";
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

import { useCallback, useEffect, useRef, useState } from "react";
import { Button, Radio, Stack } from "@mantine/core";
import { Image, Pause, Play, RefreshCw, X } from "lucide-react";
import { errorMessage, request } from "../../shared/api";
import { ErrorNotice, Modal, Spinner } from "../../shared/components";
import { formatBytes } from "../../shared/types";
import { usePolledResource } from "../../shared/usePolledResource";
import { SettingRow, SettingsCard } from "../settings/SettingsCard";

export type RebuildMode = "missing_or_failed" | "force";

export type ThumbnailRebuildIssue = { name: string; reason: string };

export type ThumbnailRebuild = {
    status:
        | "idle"
        | "running"
        | "paused"
        | "completed"
        | "cancelled"
        | "interrupted"
        | "failed";
    mode?: RebuildMode;
    phase: string;
    total: number;
    processed: number;
    generated: number;
    thumbnails_generated?: number;
    posters_generated?: number;
    storyboards_generated?: number;
    skipped: number;
    failed: number;
    source_bytes: number;
    elapsed_seconds?: number;
    eta_seconds?: number | null;
    persistence_warning?: string;
    current_bytes?: number;
    current_name?: string;
    failed_files?: ThumbnailRebuildIssue[];
    failed_files_omitted?: number;
    recent_issues?: ThumbnailRebuildIssue[];
};

export function rebuildPercent(state: ThumbnailRebuild): number | undefined {
    if (state.phase === "Finding files") return undefined;
    if (!state.total) return state.status === "completed" ? 100 : undefined;
    return Math.min(
        100,
        Math.max(0, Math.floor((state.processed / state.total) * 100)),
    );
}

export function formatDuration(seconds?: number | null): string | undefined {
    if (seconds === undefined || seconds === null || !Number.isFinite(seconds))
        return undefined;
    const total = Math.max(0, Math.floor(seconds));
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const secs = total % 60;
    if (hours > 0) return `${hours}h ${minutes}m ${secs}s`;
    if (minutes > 0) return `${minutes}m ${secs}s`;
    return `${secs}s`;
}

export function failedItemsList(
    state: ThumbnailRebuild,
): ThumbnailRebuildIssue[] {
    return state.failed_files ?? state.recent_issues ?? [];
}

const endpoint = "/api/v1/settings/thumbnails/rebuild";

type RebuildAction = "start" | "pause" | "resume" | "cancel";

export default function ThumbnailSettings({
    demoMode = false,
}: {
    demoMode?: boolean;
}) {
    const [state, setState] = useState<ThumbnailRebuild | null>(null);
    const [confirm, setConfirm] = useState(false);
    const [mode, setMode] = useState<RebuildMode>("missing_or_failed");
    const [busy, setBusy] = useState(false);
    const [refresh, setRefresh] = useState(0);
    const [loadError, setLoadError] = useState("");
    const [error, setError] = useState("");
    const action = useRef(false);
    const mounted = useRef(true);
    const generation = useRef(0);
    useEffect(() => {
        mounted.current = true;
        return () => {
            mounted.current = false;
            // oxlint-disable-next-line react-hooks/exhaustive-deps -- monotonic request-generation counter must be incremented on cleanup to invalidate in-flight requests
            ++generation.current;
        };
    }, []);
    const poll = useCallback(async (signal: AbortSignal) => {
        if (action.current) return 2000;
        const id = ++generation.current;
        try {
            const value = await request<ThumbnailRebuild>(endpoint, undefined, {
                signal,
                timeoutMs: 15000,
            });
            if (!signal.aborted && id === generation.current) {
                setState(value);
                setLoadError("");
            }
            return value.status === "running" ? 2000 : 10000;
        } catch (cause) {
            if (!signal.aborted && id === generation.current)
                setLoadError(errorMessage(cause));
            return 2000;
        }
    }, []);
    usePolledResource(poll, 10000, true, refresh);
    const change = async (kind: RebuildAction) => {
        if (demoMode || action.current) return;
        action.current = true;
        ++generation.current;
        setBusy(true);
        setError("");
        const path = kind === "start" ? endpoint : `${endpoint}/${kind}`;
        const body = kind === "start" ? { confirmed: true, mode } : {};
        try {
            const value = await request<ThumbnailRebuild>(path, body);
            if (mounted.current) {
                setState(value);
                setConfirm(false);
                setRefresh((current) => current + 1);
            }
        } catch (cause) {
            if (mounted.current) setError(errorMessage(cause));
        } finally {
            action.current = false;
            if (mounted.current) setBusy(false);
        }
    };
    const running = state?.status === "running";
    const paused =
        state?.status === "paused" || state?.status === "interrupted";
    const active = running || paused;
    const percent = state ? rebuildPercent(state) : undefined;
    const elapsed = state ? formatDuration(state.elapsed_seconds) : undefined;
    const eta =
        running &&
        state?.eta_seconds !== null &&
        state?.eta_seconds !== undefined
            ? formatDuration(state.eta_seconds)
            : undefined;
    const failedItems = state ? failedItemsList(state) : [];
    const thumbs = state?.thumbnails_generated ?? state?.generated ?? 0;
    const posters = state?.posters_generated ?? 0;
    const storyboards = state?.storyboards_generated ?? 0;
    return (
        <SettingsCard
            title="Thumbnails, posters, and storyboards"
            icon={Image}
            description="New uploads get their preview pictures automatically."
        >
            <SettingRow
                label="Files already in your drive"
                description="Create missing pictures, or all of them again. Your files stay unchanged."
                className="settings-row-buttons"
            >
                {running && (
                    <Button
                        type="button"
                        variant="default"
                        className="secondary-button"
                        leftSection={<Pause size={16} aria-hidden="true" />}
                        disabled={demoMode || busy}
                        onClick={() => void change("pause")}
                    >
                        Pause
                    </Button>
                )}
                {paused && (
                    <Button
                        type="button"
                        className="primary-button"
                        leftSection={<Play size={16} aria-hidden="true" />}
                        disabled={demoMode || busy}
                        onClick={() => void change("resume")}
                    >
                        Resume
                    </Button>
                )}
                <Button
                    type="button"
                    variant="default"
                    className="secondary-button"
                    leftSection={
                        busy ? (
                            <Spinner />
                        ) : active ? (
                            <X size={16} aria-hidden="true" />
                        ) : (
                            <RefreshCw size={16} aria-hidden="true" />
                        )
                    }
                    aria-label={
                        active
                            ? undefined
                            : "Regenerate Thumbnails, Posters, and Storyboards"
                    }
                    disabled={demoMode || busy || !state}
                    onClick={() =>
                        active ? void change("cancel") : setConfirm(true)
                    }
                >
                    {active ? "Cancel Rebuild" : "Regenerate"}
                </Button>
            </SettingRow>
            {state && state.status !== "idle" && (
                <div className="thumbnail-status">
                    <p role="status">
                        {running && <Spinner />} {state.phase}
                    </p>
                    <progress
                        aria-label="Thumbnails, posters, and storyboards regeneration progress"
                        max={100}
                        value={percent}
                    />
                    <p>
                        {state.processed} / {state.total} files checked
                        {percent !== undefined ? " · " + percent + "%" : ""}
                    </p>
                    <p>
                        {thumbs} thumbnails · {posters} posters · {storyboards}{" "}
                        storyboards · {state.skipped} skipped · {state.failed}{" "}
                        failed
                    </p>
                    <p>
                        {[
                            `${formatBytes(state.source_bytes)} read`,
                            elapsed && `${elapsed} so far`,
                            eta && `about ${eta} left`,
                        ]
                            .filter(Boolean)
                            .join(" · ")}
                    </p>
                    {running && state.current_name && (
                        <p>
                            Now: {state.current_name} ·{" "}
                            {formatBytes(state.current_bytes)} read
                        </p>
                    )}
                    {failedItems.length > 0 && (
                        <details className="settings-more">
                            <summary>
                                Failed or skipped files ({failedItems.length}
                                {(state.failed_files_omitted ?? 0) > 0
                                    ? `, ${state.failed_files_omitted} older omitted`
                                    : ""}
                                )
                            </summary>
                            <p>These files keep the pictures they had.</p>
                            <ul>
                                {failedItems.map((issue, i) => (
                                    <li key={i}>
                                        {issue.name}: {issue.reason}
                                    </li>
                                ))}
                            </ul>
                        </details>
                    )}
                </div>
            )}
            {!confirm && <ErrorNotice message={error || loadError} />}
            <ErrorNotice message={state?.persistence_warning || ""} />
            {confirm && (
                <Modal
                    title="Regenerate thumbnails, posters, and storyboards?"
                    onClose={() => {
                        if (!busy) setConfirm(false);
                    }}
                    initialFocus="[data-cancel-rebuild]"
                >
                    <Radio.Group
                        label="What to regenerate"
                        value={mode}
                        onChange={(value) => setMode(value as RebuildMode)}
                        mb="md"
                    >
                        <Stack gap="xs" mt="xs">
                            <Radio
                                value="missing_or_failed"
                                label="Missing or failed only"
                                description="Default. Reuses an existing poster when only the thumbnail is missing."
                            />
                            <Radio
                                value="force"
                                label="Everything (force)"
                                description="Re-renders and replaces all thumbnails, posters, and storyboards."
                            />
                        </Stack>
                    </Radio.Group>
                    <p>
                        This can take a long time and use substantial bandwidth
                        when many files are stored. Cached data is reused where
                        possible; PDFs are capped at 256 MiB and video reads at
                        64 MiB.
                    </p>
                    <p>
                        The task runs on the server after you close this page.
                        It processes one file at a time, yields to active
                        transfers and playback, and can be paused or cancelled
                        here. Unsupported or oversized files keep their existing
                        thumbnail, poster, storyboard, or icon.
                    </p>
                    <ErrorNotice message={error} />
                    <div className="dialog-actions">
                        <Button
                            type="button"
                            variant="default"
                            className="secondary-button"
                            data-cancel-rebuild
                            disabled={busy}
                            onClick={() => setConfirm(false)}
                        >
                            Cancel
                        </Button>
                        <Button
                            type="button"
                            className="primary-button"
                            disabled={busy}
                            onClick={() => void change("start")}
                        >
                            {busy && <Spinner />} Start Regeneration
                        </Button>
                    </div>
                </Modal>
            )}
        </SettingsCard>
    );
}

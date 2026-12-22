import { useCallback, useEffect, useRef, useState } from "react";
import { Button, Fieldset, Radio, Stack } from "@mantine/core";
import { Image, Pause, Play, RefreshCw } from "lucide-react";
import { errorMessage, request } from "../../shared/api";
import { ErrorNotice, Modal, Spinner } from "../../shared/components";
import { formatBytes } from "../../shared/types";
import { usePolledResource } from "../../shared/usePolledResource";
import "./ThumbnailSettings.css";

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
        <Fieldset
            className="performance-setting-group thumbnail-settings"
            data-hue="pink"
            legend={
                <span className="configuration-group-title">
                    <Image size={18} aria-hidden="true" />
                    Thumbnails, Posters, and Storyboards
                </span>
            }
        >
            <p className="settings-help">
                New uploads generate thumbnails, posters, and storyboards
                automatically. Run manual regeneration for files already stored
                after upgrading. Originals stay unchanged.
            </p>
            {state && state.status !== "idle" && (
                <div className="thumbnail-rebuild-status">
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
                        storyboards
                    </p>
                    <p>
                        {state.skipped} skipped · {state.failed} failed
                        {elapsed ? ` · Elapsed: ${elapsed}` : ""}
                        {eta ? ` · ETA: ${eta}` : ""}
                    </p>
                    {running && state.current_name && (
                        <p className="thumbnail-current-file">
                            {state.current_name} ·{" "}
                            {formatBytes(state.current_bytes)} read
                        </p>
                    )}
                    <p className="settings-help">
                        {formatBytes(state.source_bytes)} source data read,
                        including cached data. Existing thumbnails, posters, and
                        storyboards remain when generation fails.
                    </p>
                    {failedItems.length > 0 && (
                        <details>
                            <summary>
                                Failed or skipped files ({failedItems.length}
                                {(state.failed_files_omitted ?? 0) > 0
                                    ? `, ${state.failed_files_omitted} older omitted`
                                    : ""}
                                )
                            </summary>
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
            <div className="thumbnail-settings-buttons">
                {running && (
                    <Button
                        type="button"
                        variant="default"
                        disabled={demoMode || busy}
                        onClick={() => void change("pause")}
                    >
                        <Pause size={16} /> Pause
                    </Button>
                )}
                {paused && (
                    <Button
                        type="button"
                        disabled={demoMode || busy}
                        onClick={() => void change("resume")}
                    >
                        <Play size={16} /> Resume
                    </Button>
                )}
                <Button
                    type="button"
                    variant="default"
                    className="thumbnail-rebuild-button"
                    disabled={demoMode || busy || !state}
                    onClick={() =>
                        active ? void change("cancel") : setConfirm(true)
                    }
                >
                    {busy ? <Spinner /> : <RefreshCw size={16} />}{" "}
                    {active
                        ? "Cancel Rebuild"
                        : "Regenerate Thumbnails, Posters, and Storyboards"}
                </Button>
            </div>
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
                        className="thumbnail-rebuild-modes"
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
                    <div className="thumbnail-rebuild-actions">
                        <Button
                            type="button"
                            variant="default"
                            data-cancel-rebuild
                            disabled={busy}
                            onClick={() => setConfirm(false)}
                        >
                            Cancel
                        </Button>
                        <Button
                            type="button"
                            disabled={busy}
                            onClick={() => void change("start")}
                        >
                            {busy && <Spinner />} Start Regeneration
                        </Button>
                    </div>
                </Modal>
            )}
        </Fieldset>
    );
}

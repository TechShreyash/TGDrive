import { useEffect, useMemo, useState } from "react";
import { fileKind } from "../../shared/components";
import type { DriveItem } from "../../shared/types";
import { shareExpired } from "../shares/shareLinks";
import type { ReaderProgressMode } from "../previews/ReaderProgress";
import {
    loadServerVideoPositions,
    readLocalVideoPositions,
    videoPositionChange,
    VIDEO_POSITION_CHANGED,
    type VideoPosition,
} from "../previews/video/videoProgressHelpers";

export function shareLabel(item: DriveItem) {
    const { shared } = item;
    if (!shared || shareExpired(shared)) return "";
    return shared.by === "link"
        ? "Shared by Link"
        : "Shared Through Parent Folder";
}

export function useFileRowEnrichment({
    visibleItems,
    listingKey,
    refreshKey,
    isPublic,
    isTrash,
    loading,
    error,
    progressMode,
}: {
    visibleItems: readonly DriveItem[];
    listingKey: string;
    refreshKey: string;
    isPublic: boolean;
    isTrash: boolean;
    loading: boolean;
    error: string;
    progressMode?: ReaderProgressMode;
}) {
    // Labels of links that end while the page is open must go away.
    const [, checkExpiry] = useState(0);
    const expiring =
        !isPublic &&
        !isTrash &&
        visibleItems.some((item) => item.shared?.expires_at);
    useEffect(() => {
        if (!expiring) return;
        const timer = setInterval(() => checkExpiry((n) => n + 1), 30000);
        return () => clearInterval(timer);
    }, [expiring]);

    const videoIdsKey =
        loading || error || isTrash
            ? ""
            : visibleItems
                  .filter(
                      (item) =>
                          item.type === "file" &&
                          fileKind(item.name) === "video",
                  )
                  .map((item) => item.id)
                  .join("\n");
    const videoIds = useMemo(
        () => (videoIdsKey ? videoIdsKey.split("\n") : []),
        [videoIdsKey],
    );
    const videoMode = isPublic ? "share" : progressMode;
    const videoKey = useMemo(
        () => JSON.stringify([listingKey, videoMode, videoIds]),
        [listingKey, videoMode, videoIds],
    );
    const [videoProgress, setVideoProgress] = useState<{
        key: string;
        values: Map<string, VideoPosition>;
    }>({ key: "", values: new Map() });

    const visibleVideoProgress =
        videoProgress.key === videoKey ? videoProgress.values : undefined;

    useEffect(() => {
        if (!videoMode || videoMode === "unavailable" || !videoIds.length)
            return;
        const controller = new AbortController();
        const ids = new Set(videoIds);
        const changed = new Set<string>();
        const publish = (updater: (rows: Map<string, VideoPosition>) => void) =>
            setVideoProgress((previous) => {
                const rows = new Map(
                    previous.key === videoKey ? previous.values : [],
                );
                updater(rows);
                return { key: videoKey, values: rows };
            });
        const saved = (event: Event) => {
            const value = videoPositionChange(event);
            if (
                controller.signal.aborted ||
                !value ||
                value.mode !== videoMode ||
                !ids.has(value.fileId)
            )
                return;
            changed.add(value.fileId);
            publish((rows) => {
                rows.set(value.fileId, value.position);
            });
        };
        window.addEventListener(VIDEO_POSITION_CHANGED, saved);
        const merge = (snapshot: Record<string, VideoPosition>) => {
            if (controller.signal.aborted) return;
            publish((rows) => {
                for (const id of ids) {
                    if (changed.has(id)) continue;
                    const entry = Object.hasOwn(snapshot, id)
                        ? snapshot[id]
                        : undefined;
                    if (entry !== undefined) rows.set(id, entry);
                    else rows.delete(id);
                }
            });
        };
        if (videoMode === "server")
            void loadServerVideoPositions(videoIds, controller.signal)
                .then(merge)
                .catch(() => {});
        else merge(readLocalVideoPositions(videoIds, videoMode));
        return () => {
            controller.abort();
            window.removeEventListener(VIDEO_POSITION_CHANGED, saved);
        };
    }, [videoKey, videoIds, videoMode, refreshKey]);

    return visibleVideoProgress;
}

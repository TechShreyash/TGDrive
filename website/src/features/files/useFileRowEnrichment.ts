import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../../shared/api";
import { fileKind } from "../../shared/components";
import { itemPath, type DriveItem, type Share } from "../../shared/types";
import { shareExpired } from "../shares/shareLinks";
import type { ReaderProgressMode } from "../previews/ReaderProgress";
import {
    loadServerVideoPositions,
    readLocalVideoPositions,
    videoPositionChange,
    VIDEO_POSITION_CHANGED,
    type VideoPosition,
} from "../previews/video/videoProgressHelpers";

export interface ShareIndex {
    ids: ReadonlySet<string | undefined>;
    paths: ReadonlySet<string>;
}

export function buildShareIndex(shares: readonly Share[]): ShareIndex {
    const active = shares.filter((share) => !shareExpired(share));
    return {
        ids: new Set(active.map((share) => share.node_id)),
        paths: new Set(active.map((share) => share.path.replace(/\/+$/, ""))),
    };
}

export function findShareLabel(item: DriveItem, shareIndex: ShareIndex) {
    let path = itemPath(item);
    if (shareIndex.ids.has(item.id) || shareIndex.paths.has(path))
        return "Shared by Link";
    while (path.includes("/")) {
        path = path.slice(0, path.lastIndexOf("/"));
        if (shareIndex.paths.has(path)) return "Shared Through Parent Folder";
    }
    return "";
}

export function useFileRowEnrichment({
    visibleItems,
    listingKey,
    shareRefreshKey,
    isPublic,
    isTrash,
    loading,
    error,
    progressMode,
}: {
    visibleItems: readonly DriveItem[];
    listingKey: string;
    shareRefreshKey: string;
    isPublic: boolean;
    isTrash: boolean;
    loading: boolean;
    error: string;
    progressMode?: ReaderProgressMode;
}) {
    const [activeShares, setActiveShares] = useState<Share[]>([]);
    useEffect(() => {
        let ignore = false;
        if (isPublic || isTrash) {
            setActiveShares([]);
            return;
        }
        void api
            .shares()
            .then((result) => {
                if (!ignore) setActiveShares(result.shares);
            })
            // Keep the labels already shown: a public file must not look
            // private because one check failed.
            .catch(() => {});
        return () => {
            ignore = true;
        };
    }, [shareRefreshKey, isPublic, isTrash]);

    const [shareTick, tickShares] = useState(0);
    useEffect(() => {
        if (!activeShares.length) return;
        const timer = setInterval(() => tickShares((n) => n + 1), 30000);
        return () => clearInterval(timer);
    }, [activeShares]);

    const shareIndex = useMemo(() => {
        void shareTick;
        return buildShareIndex(activeShares);
    }, [activeShares, shareTick]);

    const sharing = useCallback(
        (item: DriveItem) => findShareLabel(item, shareIndex),
        [shareIndex],
    );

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
    }, [videoKey, videoIds, videoMode, shareRefreshKey]);

    return { sharing, visibleVideoProgress };
}

import { useEffect, useRef, useState } from "react";
import { Play } from "lucide-react";
import { FileIcon, fileKind } from "../../shared/components";
import type { DriveItem } from "../../shared/types";
import {
    fetchThumbnail,
    thumbnailCandidate,
    thumbnailUrl,
    viewportPriority,
} from "./thumbnails";
import { opensInPlayer } from "../previews/video/videoFormats";
import {
    formatVideoTime,
    type VideoPosition,
} from "../previews/video/videoProgressHelpers";

export type ThumbnailFit = "cover" | "cover-top" | "contain";

export function thumbnailFit(name: string): ThumbnailFit {
    if (name.toLowerCase().endsWith(".pdf")) return "cover-top";
    if (name.toLowerCase().endsWith(".svg") || fileKind(name) === "audio")
        return "contain";
    return "cover";
}

export default function FileThumbnail({
    item,
    auth,
    disabled = false,
    paused = false,
    compact = false,
    progress,
}: {
    item: DriveItem;
    auth: string;
    disabled?: boolean;
    paused?: boolean;
    compact?: boolean;
    progress?: VideoPosition;
}) {
    const target = useRef<HTMLDivElement>(null);
    const candidate = thumbnailCandidate(item);
    const url = thumbnailUrl(item, auth);
    const key = JSON.stringify([url, item.name, item.size, item.upload_date]);
    const [loaded, setLoaded] = useState<{ key: string; url: string | null }>();
    const source = !disabled && loaded?.key === key ? loaded.url : null;
    const [loading, setLoading] = useState(false);
    useEffect(() => {
        setLoading(false);
        const connection = (
            navigator as Navigator & { connection?: { saveData?: boolean } }
        ).connection;
        if (
            disabled ||
            paused ||
            !candidate ||
            loaded?.key === key ||
            connection?.saveData
        )
            return;
        const element = target.current!;
        let controller: AbortController | null = null;
        let visible = false;
        const load = () => {
            if (controller || !visible) return;
            const work = new AbortController();
            controller = work;
            setLoading(true);
            void fetchThumbnail(url, work.signal, () =>
                viewportPriority(
                    element.getBoundingClientRect(),
                    window.innerHeight || document.documentElement.clientHeight,
                ),
            )
                .then((result) => {
                    if (result && !work.signal.aborted && visible)
                        setLoaded({ key, url: result });
                })
                .catch(() => {})
                .finally(() => {
                    if (controller === work) {
                        controller = null;
                        setLoading(false);
                    }
                });
        };
        const observer = new IntersectionObserver(
            (entries) => {
                const entry = entries.find((value) => value.target === element);
                if (!entry) return;
                visible = entry.isIntersecting;
                if (visible) load();
                else {
                    controller?.abort();
                    controller = null;
                    setLoading(false);
                }
            },
            { rootMargin: "120px" },
        );
        observer.observe(element);
        return () => {
            visible = false;
            observer.disconnect();
            controller?.abort();
            controller = null;
        };
    }, [url, key, candidate, disabled, paused, loaded]);
    const fraction =
        progress && progress.duration_seconds > 0
            ? progress.position_seconds / progress.duration_seconds
            : 0;
    const position =
        opensInPlayer(item.name) && fraction > 0 && fraction <= 1
            ? progress
            : undefined;
    return (
        <>
            <div
                ref={target}
                className={
                    "file-tile-preview" +
                    (compact ? " file-list-thumbnail" : "") +
                    (loading ? " thumbnail-loading" : "")
                }
                data-kind={fileKind(item.name, item.type === "folder")}
                data-fit={
                    item.type === "folder" ? undefined : thumbnailFit(item.name)
                }
                data-has-image={source ? "true" : undefined}
                aria-hidden="true"
            >
                {source ? (
                    <>
                        <img
                            src={source}
                            alt=""
                            decoding="async"
                            onError={() => setLoaded({ key, url: null })}
                        />
                        {!compact && fileKind(item.name) === "video" && (
                            <span className="file-tile-play">
                                <Play size={16} />
                            </span>
                        )}
                        {/* Photos and videos explain themselves; page-like thumbnails keep their format. */}
                        {!compact &&
                            !["image", "video"].includes(
                                fileKind(item.name),
                            ) && (
                                <span className="file-tile-format">
                                    {(item.name.split(".").at(-1) || "File")
                                        .slice(0, 8)
                                        .toUpperCase()}
                                </span>
                            )}
                    </>
                ) : (
                    <>
                        <FileIcon
                            name={item.name}
                            folder={item.type === "folder"}
                        />
                        {!compact && item.type !== "folder" && (
                            <span className="file-tile-format">
                                {(item.name.split(".").at(-1) || "File")
                                    .slice(0, 8)
                                    .toUpperCase()}
                            </span>
                        )}
                    </>
                )}
                {position && (
                    <span className="file-playback-progress">
                        <span style={{ width: fraction * 100 + "%" }} />
                    </span>
                )}
            </div>
            {position && (
                <meter
                    className="sr-only"
                    min={0}
                    max={position.duration_seconds}
                    value={position.position_seconds}
                    aria-label={"Saved playback position for " + item.name}
                    aria-valuetext={
                        formatVideoTime(position.position_seconds) +
                        " of " +
                        formatVideoTime(position.duration_seconds)
                    }
                />
            )}
        </>
    );
}

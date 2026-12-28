import { useEffect, useState } from "react";
import { FileIcon } from "../../shared/components";
import type { DriveItem } from "../../shared/types";
import {
    fetchThumbnail,
    thumbnailCandidate,
    thumbnailUrl,
} from "../files/thumbnails";

/** The stored artwork of an audio file, and its icon until or unless there is one. */
export default function AudioArtwork({
    item,
    auth,
}: {
    item: DriveItem;
    auth: string;
}) {
    const url = thumbnailCandidate(item) ? thumbnailUrl(item, auth) : null;
    const [artwork, setArtwork] = useState<{ url: string; image: string }>();
    useEffect(() => {
        if (!url) return;
        const controller = new AbortController();
        fetchThumbnail(url, controller.signal, () => 0)
            .then((image) => {
                if (image && !controller.signal.aborted)
                    setArtwork({ url, image });
            })
            .catch(() => {});
        return () => controller.abort();
    }, [url]);
    if (!artwork || artwork.url !== url) return <FileIcon name={item.name} />;
    return (
        <img
            className="audio-card-artwork"
            src={artwork.image}
            alt=""
            decoding="async"
            onError={() => setArtwork(undefined)}
        />
    );
}

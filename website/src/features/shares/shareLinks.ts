import type { Share } from "../../shared/types";

export function shareExpired(share: Pick<Share, "expires_at">) {
    return (
        share.expires_at != null &&
        new Date(
            typeof share.expires_at === "number"
                ? share.expires_at * 1000
                : share.expires_at,
        ).getTime() <= Date.now()
    );
}

export function shareUrl(auth: string, nodeId: string, folder: boolean) {
    return (
        window.location.origin +
        (folder ? "/" : "/embed") +
        "?" +
        new URLSearchParams({
            path: folder ? "/share_" + nodeId : "/" + nodeId,
            auth,
        })
    );
}

/** Address a download manager can fetch, on the site the owner is browsing. */
export function downloadUrl(auth: string, nodeId: string) {
    return (
        window.location.origin +
        "/file?" +
        new URLSearchParams({ path: "/" + nodeId, auth, download: "1" })
    );
}

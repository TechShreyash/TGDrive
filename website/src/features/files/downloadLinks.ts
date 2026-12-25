import { itemPath, type DriveItem, type Share } from "../../shared/types";
import { shareExpired } from "../shares/SharesView";
import { EXPIRY_CHOICES, type ExpiryChoice } from "./LinkExpiryField";

const MINUTE = 60_000;
const DAY = 24 * 60 * MINUTE;

/** When a link ends, in milliseconds; a link without an expiry outlasts all. */
export const expiryTime = (expires: Share["expires_at"]) =>
    expires === null
        ? Infinity
        : typeof expires === "number"
          ? expires * 1000
          : Date.parse(expires);

/** The usable Download Link of a file that lasts longest. */
export function activeDownloadLink(
    shares: Share[],
    item: DriveItem,
): Share | undefined {
    return shares
        .filter(
            (share) =>
                share.kind === "download" &&
                share.path === itemPath(item) &&
                share.copyable &&
                !shareExpired(share),
        )
        .sort((a, b) =>
            expiryTime(a.expires_at) < expiryTime(b.expires_at) ? 1 : -1,
        )[0];
}

/** Whether an active password-protected link shares the file or its folders. */
export function passwordLinkCovers(shares: Share[], item: DriveItem) {
    const path = itemPath(item);
    return shares.some(
        (share) =>
            share.password_required &&
            !shareExpired(share) &&
            (path + "/").startsWith(share.path.replace(/\/$/, "") + "/"),
    );
}

export function timeLeft(expires: string | number) {
    const minutes = Math.max(
        1,
        Math.round((expiryTime(expires) - Date.now()) / MINUTE),
    );
    const [count, unit] =
        minutes < 120
            ? [minutes, "minute"]
            : minutes < 47.5 * 60
              ? [Math.round(minutes / 60), "hour"]
              : [Math.round(minutes / (24 * 60)), "day"];
    return `${count} ${unit}${count === 1 ? "" : "s"} left`;
}

/** Choices that end later than the link already does. */
export function laterExpiries(expires: string | number): ExpiryChoice[] {
    return EXPIRY_CHOICES.filter(
        (choice) =>
            choice === "never" ||
            choice === "custom" ||
            Date.now() + Number(choice) * DAY > expiryTime(expires),
    );
}

/** The choice an owner starts from; a link never becomes permanent by default. */
export function suggestedExpiry(expires: string | number): ExpiryChoice {
    const [next] = laterExpiries(expires);
    return !next || next === "never" ? "custom" : next;
}

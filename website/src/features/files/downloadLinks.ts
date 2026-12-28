import type { Share } from "../../shared/types";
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

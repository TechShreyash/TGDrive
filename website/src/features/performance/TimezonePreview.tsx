import { useEffect, useState } from "react";
import { SettingRow } from "../settings/SettingsCard";

export default function TimezonePreview({ zone }: { zone: string }) {
    const [now, setNow] = useState(() => new Date());
    useEffect(() => {
        const timer = setInterval(() => setNow(new Date()), 1000);
        return () => clearInterval(timer);
    }, []);
    let time = "";
    let date = "";
    let offset = "";
    try {
        const zoneOptions = { timeZone: zone.trim() || "invalid" };
        time = new Intl.DateTimeFormat(undefined, {
            ...zoneOptions,
            timeStyle: "short",
        }).format(now);
        date = new Intl.DateTimeFormat(undefined, {
            ...zoneOptions,
            dateStyle: "full",
        }).format(now);
        offset =
            new Intl.DateTimeFormat("en-US", {
                ...zoneOptions,
                timeZoneName: "longOffset",
            })
                .formatToParts(now)
                .find((part) => part.type === "timeZoneName")
                ?.value.replace(/^GMT/, "UTC") || "";
    } catch {
        time = "";
    }
    return (
        <SettingRow
            label="Current time"
            description={
                time
                    ? `${date} · ${offset}`
                    : "Shown once the timezone above is valid."
            }
        >
            <strong className="timezone-preview-time">{time || "–"}</strong>
        </SettingRow>
    );
}

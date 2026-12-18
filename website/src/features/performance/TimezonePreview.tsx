import { useEffect, useState } from "react";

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
        <div className="timezone-preview" data-invalid={!time || undefined}>
            <span className="timezone-preview-label">Current time</span>
            {time ? (
                <>
                    <strong className="timezone-preview-time">{time}</strong>
                    <span className="timezone-preview-date">
                        {date} · {offset}
                    </span>
                </>
            ) : (
                <span className="timezone-preview-date">
                    Enter a valid IANA timezone, such as UTC or Asia/Kolkata.
                </span>
            )}
        </div>
    );
}

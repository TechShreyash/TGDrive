import {
    numericPreferences,
    performanceCategoryKeys,
    performanceChanges,
    performanceDraft,
    resourceLimits,
    speedLimits,
    type PerformanceCategory,
    type PerformanceDraft,
    type PerformancePreferences,
} from "./performanceApi";

export interface SettingChange {
    key: keyof PerformanceDraft;
    label: string;
    from: string;
    to: string;
    /** Why this value cannot be saved. */
    error?: string;
}

const NOT_ENTERED = "no value";

function count(value: number, unit: string) {
    return `${value.toLocaleString()} ${unit}${value === 1 ? "" : "s"}`;
}

function retention(hours: string) {
    const value = Number(hours);
    if (!hours.trim() || !Number.isFinite(value)) return NOT_ENTERED;
    if (value < 1) return count(Math.round(value * 60), "minute");
    if (value >= 48 && value % 24 === 0) return count(value / 24, "day");
    return count(value, "hour");
}

function describe(
    draft: PerformanceDraft,
    key: keyof PerformanceDraft,
): { label: string; value: string } {
    if (key === "timezone")
        return {
            label: "Timezone",
            value: draft.timezone.trim() || NOT_ENTERED,
        };
    if (key === "auto_preload")
        return {
            label: "Preload during playback",
            value: draft.auto_preload ? "On" : "Off",
        };
    const speed = speedLimits.find((item) => item.key === key);
    if (speed) {
        const { mode, value } = draft[speed.key];
        return {
            label: speed.label,
            value:
                mode === "unlimited"
                    ? "Unlimited"
                    : value.trim()
                      ? `${value} Mbps`
                      : NOT_ENTERED,
        };
    }
    const limit = resourceLimits.find((item) => item.key === key);
    if (limit) {
        const { mode, value } = draft[limit.key];
        return {
            label: limit.label,
            value:
                mode === "automatic"
                    ? "Automatic"
                    : mode === "disabled"
                      ? "Disabled"
                      : mode === "none"
                        ? "No extra reserve"
                        : value.trim()
                          ? `${value} ${limit.unitLabel}`
                          : NOT_ENTERED,
        };
    }
    if (key === "cache_ttl_seconds")
        return {
            label: "Disk cache retention",
            value: retention(draft.cache_ttl_seconds),
        };
    const size = numericPreferences.find((item) => item.key === key);
    const value = size ? draft[size.key] : "";
    return {
        label: "File split size",
        value: value.trim() ? `${value} MiB` : NOT_ENTERED,
    };
}

/** What Save would change in one section, and what stops it. */
export function settingChanges(
    draft: PerformanceDraft,
    saved: PerformancePreferences,
    category: PerformanceCategory,
): SettingChange[] {
    const baseline = performanceDraft(saved);
    const result: SettingChange[] = [];
    for (const key of performanceCategoryKeys(category)) {
        let error: string | undefined;
        try {
            const only = { ...baseline, [key]: draft[key] };
            if (!Object.keys(performanceChanges(only, saved)).length) continue;
        } catch (cause) {
            error = cause instanceof Error ? cause.message : String(cause);
        }
        const next = describe(draft, key);
        result.push({
            key,
            label: next.label,
            from: describe(baseline, key).value,
            to: next.value,
            error,
        });
    }
    return result;
}

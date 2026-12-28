import { NativeSelect, NumberInput } from "@mantine/core";
import type { ReactNode } from "react";
import { SettingRow } from "../settings/SettingsCard";
import type {
    numericPreferences,
    PerformancePreferences,
    ResourceLimitDraft,
    ResourceLimitKey,
    resourceLimits,
    SpeedLimitDraft,
    speedLimits,
} from "./performanceApi";

export const RETENTION_UNITS = {
    minutes: 60,
    hours: 3600,
    days: 86400,
} as const;
export type RetentionUnit = keyof typeof RETENTION_UNITS;

/** An error below its control, announced when it appears. */
export function fieldError(message?: string) {
    return message ? <span role="alert">{message}</span> : undefined;
}

export function NumericPreferenceField({
    definition,
    value,
    disabled,
    error,
    onChange,
}: {
    definition: (typeof numericPreferences)[number];
    value: string;
    disabled: boolean;
    error?: string;
    onChange: (value: string) => void;
}) {
    const id = "perf-" + definition.key;
    return (
        <SettingRow
            label={definition.label}
            labelFor={id}
            description="Telegram stores a large file in parts of at most this size."
            descriptionId={id + "-help"}
            help={<p>{definition.help}</p>}
        >
            <NumberInput
                hideControls
                id={id}
                min={definition.min}
                max={definition.max}
                step={definition.unit === 1 ? 1 : 0.25}
                allowDecimal={definition.unit !== 1}
                allowNegative={false}
                aria-label={definition.label}
                aria-describedby={id + "-help"}
                required
                disabled={disabled}
                error={fieldError(error)}
                value={value}
                onChange={(next) => onChange(String(next))}
            />
        </SettingRow>
    );
}

export function RetentionField({
    hours,
    unit,
    disabled,
    error,
    onUnit,
    onChange,
}: {
    /** The draft keeps hours, whichever unit is shown. */
    hours: string;
    unit: RetentionUnit;
    disabled: boolean;
    error?: string;
    onUnit: (unit: RetentionUnit) => void;
    onChange: (hours: string) => void;
}) {
    const seconds = RETENTION_UNITS[unit];
    return (
        <SettingRow
            label="Disk cache retention"
            labelFor="disk-cache-retention"
            description="Media that nobody opens for this long is removed."
            descriptionId="disk-cache-retention-help"
            help={
                <p>
                    Opening a file starts the time again. TGDrive may remove
                    media sooner when the cache or the disk is full. Files in
                    Telegram and backup archives are not affected, and neither
                    is the memory cache. Minimum: 1 minute; default: 24 hours (1
                    day).
                </p>
            }
        >
            <div className="settings-control-pair">
                <NumberInput
                    hideControls
                    id="disk-cache-retention"
                    aria-label="Disk cache retention"
                    aria-describedby="disk-cache-retention-help"
                    min={60 / seconds}
                    max={Number.MAX_SAFE_INTEGER / seconds}
                    step={1}
                    allowNegative={false}
                    required
                    disabled={disabled}
                    error={Boolean(error)}
                    value={
                        hours.trim()
                            ? String((Number(hours) * 3600) / seconds)
                            : ""
                    }
                    onChange={(value) =>
                        onChange(
                            value === ""
                                ? ""
                                : String((Number(value) * seconds) / 3600),
                        )
                    }
                />
                <NativeSelect
                    aria-label="Disk cache retention unit"
                    value={unit}
                    disabled={disabled}
                    data={[
                        { value: "minutes", label: "Minutes" },
                        { value: "hours", label: "Hours" },
                        { value: "days", label: "Days" },
                    ]}
                    onChange={(event) =>
                        onUnit(event.currentTarget.value as RetentionUnit)
                    }
                />
            </div>
            {error && (
                <p className="settings-field-error" role="alert">
                    {error}
                </p>
            )}
        </SettingRow>
    );
}

const limitText: Record<ResourceLimitKey, { line: string; help: ReactNode }> = {
    cache_disk_limit_bytes: {
        line: "Disk space for recently used media.",
        help: (
            <p>
                Copies of recently used media, so they open faster. Files stay
                in Telegram. Automatic is a tenth of the disk, from 10 to 100
                GiB. TGDrive uses less when the disk gets full. Disabled keeps
                no copies on the disk.
            </p>
        ),
    },
    cache_memory_limit_bytes: {
        line: "Server memory for recently used media.",
        help: (
            <p>
                The fastest copies of recently used media, and data on its way
                to the disk cache. This is a part of the server's memory, not a
                limit for all of TGDrive. Automatic is about a seventh of the
                memory that TGDrive may use, and less on a small server. TGDrive
                uses less when memory runs low. Disabled keeps no copies in
                memory.
            </p>
        ),
    },
    stream_memory_limit_bytes: {
        line: "Server memory for files that are being sent right now.",
        help: (
            <p>
                Separate from the media memory cache, and not a limit for the
                total process memory. Automatic is about as much as for the
                media memory cache. TGDrive starts with a small part and uses
                more only when streams have to wait and the server has memory to
                spare. Unknown memory does not cause growth. After you lower the
                limit, running streams finish with the memory that they have.
            </p>
        ),
    },
    max_concurrent_transfers: {
        line: "Uploads, links and torrents that run at the same time.",
        help: (
            <p>
                Automatic follows the CPU cores of the server. A change applies
                immediately, without a restart.
            </p>
        ),
    },
    staging_limit_bytes: {
        line: "Disk space for unfinished uploads, imports and archives.",
        help: (
            <p>
                Uploads, imports and archives share this space, and new work has
                to fit in it. Automatic is half of the disk, and at least 16
                GiB, as long as that much is free. Work that has already started
                keeps its space when you lower the limit.
            </p>
        ),
    },
    protected_free_bytes: {
        line: "Left free on the server's disks.",
        help: (
            <p>
                Applies to the disks of the media cache and of unfinished
                uploads. Space that running uploads have reserved is extra. In
                Docker or a virtual machine, the reported free space can differ
                from the real disk. Preview pictures and recovery archives have
                their own space.
            </p>
        ),
    },
};

/** The value that Automatic stands for on this server, such as "10 GiB". */
function automaticLabel(
    { key, unit, unitLabel }: (typeof resourceLimits)[number],
    saved: PerformancePreferences,
) {
    const automatic =
        key === "protected_free_bytes"
            ? undefined
            : saved.auto_resource_limits?.[key];
    if (typeof automatic !== "number") return "Automatic";
    if (unit === 1)
        return `Automatic: ${automatic} ${automatic === 1 ? unitLabel.replace(/s$/, "") : unitLabel}`;
    return `Automatic: up to ${(automatic / unit).toLocaleString(undefined, { maximumFractionDigits: 1 })} ${unitLabel}`;
}

export function ResourceLimitField({
    definition,
    value,
    saved,
    disabled,
    error,
    onChange,
}: {
    definition: (typeof resourceLimits)[number];
    value: ResourceLimitDraft;
    saved: PerformancePreferences;
    disabled: boolean;
    error?: string;
    onChange: (next: ResourceLimitDraft) => void;
}) {
    const { key, label, unit, unitLabel, zeroMode } = definition;
    const id = "limit-mode-" + key;
    const text = limitText[key];
    const reserve = saved.auto_free_space_reserve;
    return (
        <SettingRow
            label={label}
            labelFor={id}
            description={
                <>
                    {text.line}
                    {key === "protected_free_bytes" && reserve && (
                        <>
                            {" "}
                            Automatic: the larger of{" "}
                            {(
                                reserve.minimum_bytes / unit
                            ).toLocaleString()}{" "}
                            {unitLabel} and {reserve.fraction * 100}%.
                        </>
                    )}
                </>
            }
            descriptionId={id + "-help"}
            help={text.help}
        >
            <NativeSelect
                id={id}
                aria-label={label + " mode"}
                aria-describedby={id + "-help"}
                disabled={disabled}
                value={value.mode}
                data={[
                    {
                        value: "automatic",
                        label: automaticLabel(definition, saved),
                    },
                    {
                        value: "custom",
                        label:
                            key === "protected_free_bytes"
                                ? "Custom reserve"
                                : "Custom limit",
                    },
                    ...(zeroMode
                        ? [
                              {
                                  value: zeroMode,
                                  label:
                                      zeroMode === "disabled"
                                          ? "Disabled"
                                          : "No extra reserve",
                              },
                          ]
                        : []),
                ]}
                onChange={(event) =>
                    onChange({
                        ...value,
                        mode: event.currentTarget
                            .value as ResourceLimitDraft["mode"],
                    })
                }
            />
            {value.mode === "custom" && (
                <NumberInput
                    hideControls
                    aria-label={unit === 1 ? label : `${label} (${unitLabel})`}
                    min={definition.min ?? 0}
                    max={definition.max}
                    allowDecimal={unit !== 1}
                    allowNegative={false}
                    step={unitLabel === "GiB" ? 0.25 : 1}
                    suffix={" " + unitLabel}
                    placeholder={"Enter " + unitLabel}
                    required
                    disabled={disabled}
                    error={fieldError(error)}
                    value={value.value}
                    onChange={(amount) =>
                        onChange({ ...value, value: String(amount) })
                    }
                />
            )}
        </SettingRow>
    );
}

export function SpeedLimitField({
    definition: { key, label },
    value,
    disabled,
    error,
    onChange,
}: {
    definition: (typeof speedLimits)[number];
    value: SpeedLimitDraft;
    disabled: boolean;
    error?: string;
    onChange: (next: SpeedLimitDraft) => void;
}) {
    const id = "speed-mode-" + key;
    return (
        <SettingRow
            label={label}
            labelFor={id}
            description={
                key === "upload_limit_bytes_per_second"
                    ? "To Telegram and to people who open files."
                    : "From your devices, links, torrents and Telegram."
            }
            descriptionId={id + "-help"}
        >
            <NativeSelect
                id={id}
                aria-label={label + " limit mode"}
                aria-describedby={id + "-help"}
                disabled={disabled}
                value={value.mode}
                data={[
                    { value: "unlimited", label: "Unlimited" },
                    { value: "custom", label: "Custom limit" },
                ]}
                onChange={(event) =>
                    onChange({
                        ...value,
                        mode: event.currentTarget
                            .value as SpeedLimitDraft["mode"],
                    })
                }
            />
            {value.mode === "custom" && (
                <NumberInput
                    hideControls
                    aria-label={label + " limit (Mbps)"}
                    suffix=" Mbps"
                    placeholder="Enter Mbps"
                    min={0.008192}
                    step={1}
                    decimalScale={6}
                    allowNegative={false}
                    required
                    disabled={disabled}
                    error={fieldError(error)}
                    value={value.value}
                    onChange={(amount) =>
                        onChange({ ...value, value: String(amount) })
                    }
                />
            )}
        </SettingRow>
    );
}

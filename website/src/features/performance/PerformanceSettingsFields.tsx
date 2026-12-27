import {
    NativeSelect,
    NumberInput,
    type NumberInputHandlers,
} from "@mantine/core";
import { Minus, Plus } from "lucide-react";
import type { MutableRefObject } from "react";
import SettingHelp from "../../shared/SettingHelp";
import type {
    numericPreferences,
    PerformanceDraft,
    PerformancePreferences,
    resourceLimits,
    ResourceLimitDraft,
} from "./performanceApi";

export function NumericPreferenceField({
    definition,
    draft,
    busy,
    demoMode,
    steppers,
    onChange,
}: {
    definition: (typeof numericPreferences)[number];
    draft: PerformanceDraft;
    busy: boolean;
    demoMode: boolean;
    steppers: MutableRefObject<
        Partial<Record<string, NumberInputHandlers | undefined>>
    >;
    onChange: (value: string) => void;
}) {
    return (
        <div className="performance-field">
            <div>
                <label htmlFor={"perf-" + definition.key}>
                    {definition.label}
                </label>
                <SettingHelp label={definition.label}>
                    <p>{definition.help}</p>
                </SettingHelp>
                <p id={"perf-help-" + definition.key}>{definition.help} </p>
            </div>
            <div className="configuration-value number-control">
                <button
                    type="button"
                    className="number-step"
                    tabIndex={-1}
                    aria-label={"Decrease " + definition.label}
                    disabled={
                        demoMode ||
                        busy ||
                        Number(draft[definition.key]) <= definition.min
                    }
                    onClick={() =>
                        steppers.current[definition.key]?.decrement()
                    }
                >
                    <Minus size={16} aria-hidden="true" />
                </button>
                <NumberInput
                    hideControls
                    handlersRef={(handlers) => {
                        steppers.current[definition.key] =
                            handlers ?? undefined;
                    }}
                    id={"perf-" + definition.key}
                    min={definition.min}
                    max={definition.max}
                    step={definition.unit === 1 ? 1 : 0.25}
                    allowDecimal={definition.unit !== 1}
                    allowNegative={false}
                    aria-label={definition.label}
                    required
                    disabled={demoMode || busy}
                    aria-describedby={"perf-help-" + definition.key}
                    value={draft[definition.key]}
                    onChange={(value) => onChange(String(value))}
                />
                {definition.unitLabel && (
                    <span className="number-unit" aria-hidden="true">
                        {definition.unitLabel}
                    </span>
                )}
                <button
                    type="button"
                    className="number-step"
                    tabIndex={-1}
                    aria-label={"Increase " + definition.label}
                    disabled={
                        demoMode ||
                        busy ||
                        Number(draft[definition.key]) >=
                            (definition.max ?? Infinity)
                    }
                    onClick={() =>
                        steppers.current[definition.key]?.increment()
                    }
                >
                    <Plus size={16} aria-hidden="true" />
                </button>
            </div>
        </div>
    );
}

export function ResourceLimitField({
    definition,
    draft,
    saved,
    busy,
    demoMode,
    onChange,
}: {
    definition: (typeof resourceLimits)[number];
    draft: PerformanceDraft;
    saved: PerformancePreferences | null;
    busy: boolean;
    demoMode: boolean;
    onChange: (next: ResourceLimitDraft) => void;
}) {
    const value = draft[definition.key];
    const automatic =
        definition.key === "protected_free_bytes"
            ? saved?.auto_free_space_reserve
            : saved?.auto_resource_limits?.[definition.key];
    const automaticLabel =
        typeof automatic === "number"
            ? (definition.unit === 1
                  ? "Automatic for this server: "
                  : "Automatic ceiling: ") +
              (automatic / definition.unit).toLocaleString() +
              " " +
              definition.unitLabel
            : automatic && typeof automatic === "object"
              ? "Automatic: the larger of " +
                (automatic.minimum_bytes / definition.unit).toLocaleString() +
                " " +
                definition.unitLabel +
                " and " +
                automatic.fraction * 100 +
                "% of the reported volume."
              : "Automatic limit unavailable.";

    return (
        <div className="performance-field">
            <div>
                <label htmlFor={"limit-mode-" + definition.key}>
                    {definition.label}
                </label>
                <SettingHelp label={definition.label}>
                    <p>
                        {definition.key === "stream_memory_limit_bytes"
                            ? "A ceiling for temporary shared stream buffers, separate from retained RAM cache and total process memory. Automatic sizing starts at a small part of the ceiling and grows only with observed foreground waits and verified headroom. Unknown memory does not cause growth. Owned reservations drain safely after a lower ceiling."
                            : definition.key === "protected_free_bytes"
                              ? "Space left free on the reported media-cache and upload volumes. It is separate from outstanding upload reservations. In Docker or a VM, the visible volume may differ from the physical host."
                              : definition.key === "max_concurrent_transfers"
                                ? "Simultaneous URL downloads, torrent imports, and upload slots. Automatic follows the CPU cores of the server. Applies immediately without restarting."
                                : definition.key === "staging_limit_bytes"
                                  ? "Uploads, imports and archives reserve this temporary disk space. Lowering the limit preserves existing reservations; new work must fit."
                                  : "Disposable media copies retained for future reads. Automatic selects a resource-based ceiling; custom sets your ceiling; disabled stops retention in this tier. Originals remain in Telegram. Memory cache is part of server RAM."}
                    </p>
                </SettingHelp>
                <p id={"limit-help-" + definition.key}>
                    {value.mode === "automatic"
                        ? automaticLabel
                        : value.mode === "disabled"
                          ? "This media retention tier is disabled."
                          : value.mode === "none"
                            ? "No additional TGDrive free-space reserve."
                            : definition.key === "protected_free_bytes"
                              ? "Minimum free space on media-cache and upload volumes."
                              : definition.unit === 1
                                ? "Maximum number at the same time."
                                : "Maximum " +
                                  definition.unitLabel +
                                  "; automatic tuning may use less."}
                </p>
            </div>
            <div className="configuration-value resource-limit-controls">
                <NativeSelect
                    id={"limit-mode-" + definition.key}
                    aria-label={definition.label + " mode"}
                    aria-describedby={"limit-help-" + definition.key}
                    disabled={demoMode || busy}
                    value={value.mode}
                    data={[
                        { value: "automatic", label: "Automatic" },
                        {
                            value: "custom",
                            label:
                                definition.key === "protected_free_bytes"
                                    ? "Custom reserve"
                                    : "Custom limit",
                        },
                        ...(definition.zeroMode
                            ? [
                                  {
                                      value: definition.zeroMode,
                                      label:
                                          definition.zeroMode === "disabled"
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
                        aria-label={
                            definition.unit === 1
                                ? definition.label
                                : definition.label +
                                  " (" +
                                  definition.unitLabel +
                                  ")"
                        }
                        min={definition.min ?? 0}
                        max={definition.max}
                        allowDecimal={definition.unit !== 1}
                        allowNegative={false}
                        step={definition.unitLabel === "GiB" ? 0.25 : 1}
                        suffix={" " + definition.unitLabel}
                        required
                        disabled={demoMode || busy}
                        value={value.value}
                        onChange={(amount) =>
                            onChange({ ...value, value: String(amount) })
                        }
                    />
                )}
            </div>
        </div>
    );
}

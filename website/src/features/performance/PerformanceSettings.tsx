import {
    useCallback,
    useEffect,
    useRef,
    useState,
    type FormEvent,
} from "react";
import { Button, TextInput } from "@mantine/core";
import {
    Database,
    ExternalLink,
    Gauge,
    Globe,
    PlayCircle,
    RefreshCw,
    RotateCcw,
    Upload,
} from "lucide-react";
import { ApiError, errorMessage } from "../../shared/api";
import { ErrorNotice, Spinner } from "../../shared/components";
import DemoModeNotice from "../../shared/DemoModeNotice";
import { useManualRefresh } from "../../shared/useManualRefresh";
import BotModeSettings from "../settings/BotModeSettings";
import {
    SettingRow,
    SettingsCard,
    SettingSwitch,
} from "../settings/SettingsCard";
import WebDavSettings from "../settings/WebDavSettings";
import {
    numericPreferences,
    speedLimits,
    resourceLimits,
    performanceApi,
    performanceChanges,
    performanceDraft,
    performanceCategoryDraft,
    performanceCategoryKeys,
    type PerformanceCategory,
    type PerformanceDraft,
    type PerformancePreferences,
    type ResourceLimitKey,
} from "./performanceApi";
import {
    fieldError,
    NumericPreferenceField,
    ResourceLimitField,
    RetentionField,
    SpeedLimitField,
    type RetentionUnit,
} from "./PerformanceSettingsFields";
import { settingChanges } from "./settingChanges";
import SettingsSaveBar from "./SettingsSaveBar";
import ThumbnailSettings from "./ThumbnailSettings";
import TimezonePreview from "./TimezonePreview";
import "./Performance.css";

const SECTIONS: Record<
    PerformanceCategory,
    { title: string; description: string }
> = {
    cache: {
        title: "Cache and preloading",
        description:
            "Keep recently used media on the server, so it opens faster.",
    },
    transfers: {
        title: "Transfer limits",
        description:
            "How fast files move, how many at once, and how much space they may use.",
    },
    "bot-imports": {
        title: "Bot imports",
        description:
            "Who can send files to your Telegram bot, and how they are saved.",
    },
    webdav: {
        title: "Use TGDrive from a computer",
        description:
            "Open your files in Windows Explorer, macOS Finder and other programs.",
    },
    regional: {
        title: "Regional settings",
        description: "The timezone for dates and share expiry.",
    },
};
const SAVED_NOTICES: Partial<Record<PerformanceCategory, string>> = {
    cache: "Cache settings saved.",
    transfers:
        "Transfer settings saved. Running transfers use the new speeds and limits, and keep the file parts that they planned.",
    regional: "Timezone saved for this installation.",
};
/** Sections with drafts that wait for Save. The others save each change at once. */
const DRAFT_SECTIONS: { section: PerformanceCategory; tab: string }[] = [
    { section: "cache", tab: "Cache" },
    { section: "transfers", tab: "Transfer limits" },
    { section: "regional", tab: "Timezone" },
];

/** Unsaved changes of a closed Settings page, until it opens again. */
let keptChanges: Partial<PerformanceDraft> = {};

export default function PerformanceSettings({
    onSaved,
    onNotice,
    category = "cache",
    demoMode = false,
}: {
    onSaved?: (value: PerformancePreferences) => void;
    onNotice?: (message: string, error?: boolean) => void;
    category?: PerformanceCategory;
    demoMode?: boolean;
} = {}) {
    const [saved, setSaved] = useState<PerformancePreferences | null>(null);
    const [draft, setDraft] = useState<PerformanceDraft | null>(null);
    const [loading, setLoading] = useState(true);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState("");
    /** Why a value cannot be saved, shown at its field after Save. */
    const [fieldErrors, setFieldErrors] = useState<
        Partial<Record<keyof PerformanceDraft, string>>
    >({});
    const [rejections, setRejections] = useState(0);
    const [notice, setNotice] = useState("");
    const [conflict, setConflict] = useState(false);
    const [retentionUnit, setRetentionUnit] = useState<RetentionUnit>("hours");
    const latestLoad = useRef(0);
    const timezoneField = useRef<HTMLInputElement>(null);
    const formRef = useRef<HTMLFormElement>(null);
    const { refreshing, run } = useManualRefresh(
        onNotice ||
            ((message, failed) => {
                if (failed) setError(message);
                else setNotice(message);
            }),
    );
    const load = useCallback(async (signal?: AbortSignal, manual = false) => {
        const request = ++latestLoad.current;
        if (!manual) setLoading(true);
        setError("");
        setFieldErrors({});
        try {
            const value = await performanceApi.settings(signal);
            if (signal?.aborted || request !== latestLoad.current) return false;
            setSaved(value);
            setDraft({ ...performanceDraft(value), ...keptChanges });
            keptChanges = {};
            setConflict(false);
            setNotice("");
            return true;
        } catch (cause) {
            if (!signal?.aborted && request === latestLoad.current)
                setError(errorMessage(cause));
            if (manual) throw cause;
            return false;
        } finally {
            if (!signal?.aborted && request === latestLoad.current)
                setLoading(false);
        }
    }, []);
    const reloadSettings = () =>
        void run(
            (signal) => load(signal, true),
            "Performance settings refreshed.",
        );
    useEffect(() => {
        const controller = new AbortController();
        void load(controller.signal);
        return () => controller.abort();
    }, [load]);
    useEffect(() => {
        setNotice("");
        setError("");
        setFieldErrors({});
        // The row of sections scrolls on a small phone.
        document
            .querySelector('.settings-sections [aria-current="page"]')
            ?.scrollIntoView({ block: "nearest", inline: "nearest" });
    }, [category]);
    useEffect(() => {
        if (busy || !rejections) return;
        const field = formRef.current?.querySelector<HTMLElement>(
            '[aria-invalid="true"]',
        );
        field?.closest("details")?.setAttribute("open", "");
        field?.focus();
    }, [rejections, busy]);
    useEffect(() => {
        const viewport = window.visualViewport;
        if (
            category !== "regional" ||
            !viewport ||
            !matchMedia("(pointer: coarse)").matches
        )
            return;

        let { width, height } = viewport;
        let form: HTMLFormElement | null = null;
        let frame = 0;
        const onResize = () => {
            cancelAnimationFrame(frame);
            frame = requestAnimationFrame(() => {
                const sameWidth = Math.abs(viewport.width - width) < 1;
                const shrinking = sameWidth && viewport.height < height;
                ({ width, height } = viewport);

                const field = timezoneField.current;
                if (!sameWidth || !field || field !== document.activeElement) {
                    form?.style.removeProperty("margin-block-end");
                    form = null;
                    return;
                }
                if (!shrinking && !form) return;
                const workspace = field.closest<HTMLElement>(".workspace");
                if (!workspace) return;

                const bounds = workspace.getBoundingClientRect();
                const top = Math.max(bounds.top, viewport.offsetTop);
                const bottom = Math.min(
                    bounds.bottom,
                    viewport.offsetTop + height,
                );
                form = field.form;
                // A keyboard that covers the layout can obscure the end of the form.
                form?.style.setProperty(
                    "margin-block-end",
                    `${bounds.bottom - bottom}px`,
                );
                if (!shrinking) return;

                const input = field.getBoundingClientRect();
                const saveBar =
                    form?.querySelector<HTMLElement>(".settings-save")
                        ?.offsetHeight ?? 0;
                const end = bottom - saveBar - 8;
                if (input.bottom > end)
                    workspace.scrollTop += input.bottom - end;
                else if (input.top < top + 8)
                    workspace.scrollTop += input.top - top - 8;
            });
        };
        viewport.addEventListener("resize", onResize);
        return () => {
            viewport.removeEventListener("resize", onResize);
            cancelAnimationFrame(frame);
            form?.style.removeProperty("margin-block-end");
        };
    }, [category]);
    const draftChanges = (section: PerformanceCategory) =>
        saved && draft ? settingChanges(draft, saved, section) : [];
    const changes = draftChanges(category);
    const waiting = DRAFT_SECTIONS.filter(
        ({ section }) => section !== category && draftChanges(section).length,
    );
    const unsaved = !demoMode && changes.length + waiting.length > 0;
    useEffect(() => {
        if (!unsaved) return;
        const warn = (event: BeforeUnloadEvent) => {
            event.preventDefault();
            event.returnValue = "";
        };
        window.addEventListener("beforeunload", warn);
        return () => window.removeEventListener("beforeunload", warn);
    }, [unsaved]);
    const unsavedChanges = useRef<Partial<PerformanceDraft>>({});
    useEffect(() => {
        unsavedChanges.current =
            unsaved && saved && draft
                ? Object.fromEntries(
                      DRAFT_SECTIONS.flatMap(({ section }) =>
                          settingChanges(draft, saved, section),
                      ).map(({ key }) => [key, draft[key]]),
                  )
                : {};
    }, [unsaved, saved, draft]);
    useEffect(
        () => () => {
            keptChanges = { ...keptChanges, ...unsavedChanges.current };
        },
        [],
    );
    const changed = !demoMode && changes.length > 0;
    useEffect(() => {
        // The bar with Save appears over the page; keep the control in use clear.
        const control = document.activeElement;
        if (changed && formRef.current?.contains(control))
            control?.scrollIntoView({ block: "nearest" });
    }, [changed]);

    const edit = (change: Partial<PerformanceDraft>) => {
        setDraft((current) => current && { ...current, ...change });
        setFieldErrors((current) => {
            const next = { ...current };
            for (const key of Object.keys(change) as (keyof PerformanceDraft)[])
                delete next[key];
            return next;
        });
        setError("");
        setNotice("");
    };
    /** Puts the values of this section back to those of a saved policy. */
    const loadValues = (policy: Parameters<typeof performanceDraft>[0]) => {
        const values = performanceDraft(policy);
        edit(
            Object.fromEntries(
                performanceCategoryKeys(category).map((key) => [
                    key,
                    values[key],
                ]),
            ),
        );
    };
    const restoreDefaults = () => {
        if (!saved?.defaults || !draft) return;
        loadValues(saved.defaults);
        const next = performanceCategoryDraft(
            performanceDraft(saved.defaults),
            saved,
            category,
        );
        if (!settingChanges(next, saved, category).length)
            setNotice("This section already uses the default values.");
    };
    const save = async (event: FormEvent) => {
        event.preventDefault();
        if (demoMode || busy || conflict || !saved || !draft || !changes.length)
            return;
        setError("");
        setNotice("");
        const invalid = changes.filter((change) => change.error);
        setFieldErrors(
            Object.fromEntries(invalid.map(({ key, error }) => [key, error])),
        );
        if (invalid.length) {
            setRejections((current) => current + 1);
            return;
        }
        setBusy(true);
        try {
            const value = await performanceApi.save(
                performanceChanges(
                    performanceCategoryDraft(draft, saved, category),
                    saved,
                ),
                saved.revision,
            );
            setSaved(value);
            const refreshed = performanceDraft(value);
            const baseline = performanceDraft(saved);
            const next = { ...draft };
            for (const key of Object.keys(
                refreshed,
            ) as (keyof PerformanceDraft)[])
                if (
                    performanceCategoryKeys(category).includes(key) ||
                    JSON.stringify(draft[key]) === JSON.stringify(baseline[key])
                )
                    Object.assign(next, { [key]: refreshed[key] });
            setDraft(next);
            setNotice(SAVED_NOTICES[category] ?? "");
            setConflict(false);
            onSaved?.(value);
        } catch (cause) {
            if (
                category === "regional" &&
                cause instanceof ApiError &&
                cause.status === 422
            ) {
                setFieldErrors({
                    timezone:
                        "Choose an IANA timezone supported by this server, such as UTC.",
                });
                setRejections((current) => current + 1);
            } else {
                setError(errorMessage(cause));
            }
            setConflict(cause instanceof ApiError && cause.status === 409);
        } finally {
            setBusy(false);
        }
    };
    const disabled = demoMode || busy;
    const limitField = (key: ResourceLimitKey) => {
        const definition = resourceLimits.find((item) => item.key === key);
        return (
            draft &&
            saved &&
            definition && (
                <ResourceLimitField
                    key={key}
                    definition={definition}
                    value={draft[key]}
                    saved={saved}
                    disabled={disabled}
                    error={fieldErrors[key]}
                    onChange={(next) => edit({ [key]: next })}
                />
            )
        );
    };
    const drafted = DRAFT_SECTIONS.some(({ section }) => section === category);
    return (
        <section
            className="performance-settings"
            aria-labelledby="performance-settings-heading"
        >
            {demoMode && (
                <DemoModeNotice>
                    Public demo: settings are read-only.
                </DemoModeNotice>
            )}
            <div className="settings-head">
                <div>
                    <h2 id="performance-settings-heading">
                        {SECTIONS[category].title}
                    </h2>
                    <p>{SECTIONS[category].description}</p>
                </div>
                {drafted && saved && (
                    <Button
                        type="button"
                        className="text-button"
                        variant="subtle"
                        leftSection={<RotateCcw size={15} aria-hidden="true" />}
                        disabled={disabled || conflict || !saved.defaults}
                        onClick={restoreDefaults}
                    >
                        Restore defaults
                    </Button>
                )}
                <a
                    className="settings-link"
                    href={
                        saved?.documentation_url ||
                        "https://github.com/TechShreyash/TGDrive/blob/main/docs/configuration.md"
                    }
                    target="_blank"
                    rel="noopener noreferrer"
                >
                    Configuration guide{" "}
                    <ExternalLink size={14} aria-hidden="true" />
                </a>
            </div>
            {!demoMode && waiting.length > 0 && (
                <p className="settings-waiting">
                    Changes in {waiting.map(({ tab }) => tab).join(" and ")} are
                    not saved yet.
                </p>
            )}
            {category === "bot-imports" ? (
                <BotModeSettings demoMode={demoMode} onNotice={onNotice} />
            ) : category === "webdav" ? (
                <WebDavSettings demoMode={demoMode} />
            ) : loading ? (
                <p className="performance-loading" role="status">
                    <Spinner /> Loading settings…
                </p>
            ) : saved && draft ? (
                <form
                    ref={formRef}
                    className="settings-stack"
                    noValidate
                    onSubmit={(event) => void save(event)}
                >
                    {category === "cache" && (
                        <>
                            <SettingsCard
                                title="Media cache limits"
                                icon={Database}
                                description="How much recently used media the server keeps, and for how long."
                            >
                                {limitField("cache_disk_limit_bytes")}
                                {limitField("cache_memory_limit_bytes")}
                                <RetentionField
                                    hours={draft.cache_ttl_seconds}
                                    unit={retentionUnit}
                                    disabled={disabled}
                                    error={fieldErrors.cache_ttl_seconds}
                                    onUnit={setRetentionUnit}
                                    onChange={(cache_ttl_seconds) =>
                                        edit({ cache_ttl_seconds })
                                    }
                                />
                                <details className="settings-more">
                                    <summary>
                                        Advanced storage protection
                                    </summary>
                                    {limitField("protected_free_bytes")}
                                </details>
                            </SettingsCard>
                            <SettingsCard
                                title="Playback"
                                icon={PlayCircle}
                                description="How the server prepares video and audio while you play it."
                            >
                                <SettingSwitch
                                    label="Preload during playback"
                                    description="Loads the next part of a video or song before you need it."
                                    help={
                                        <p>
                                            Playback and downloads always come
                                            first. When this is off, a player
                                            still reads a little ahead, and you
                                            can still preload whole files
                                            yourself.
                                        </p>
                                    }
                                    checked={draft.auto_preload}
                                    disabled={disabled}
                                    onChange={(auto_preload) =>
                                        edit({ auto_preload })
                                    }
                                />
                                {limitField("stream_memory_limit_bytes")}
                            </SettingsCard>
                        </>
                    )}
                    {category === "transfers" && (
                        <>
                            <SettingsCard
                                title="File transfer speeds"
                                icon={Gauge}
                                description="One limit for each direction, shared by all accounts."
                                help={
                                    <>
                                        <p>
                                            To leave room for other traffic, run
                                            a speed test on the server and start
                                            at about 80% of each result.
                                        </p>
                                        <p>
                                            The limits cover file data. Network
                                            overhead can add a little, and
                                            copies made inside Telegram do not
                                            count. Torrents always keep a share
                                            for themselves. With a very low
                                            limit, a transfer can take minutes
                                            to show progress.
                                        </p>
                                    </>
                                }
                            >
                                {speedLimits.map((definition) => (
                                    <SpeedLimitField
                                        key={definition.key}
                                        definition={definition}
                                        value={draft[definition.key]}
                                        disabled={disabled}
                                        error={fieldErrors[definition.key]}
                                        onChange={(next) =>
                                            edit({ [definition.key]: next })
                                        }
                                    />
                                ))}
                            </SettingsCard>
                            <SettingsCard
                                title="Uploads and imports"
                                icon={Upload}
                                description="How much the server takes on at once."
                            >
                                {limitField("max_concurrent_transfers")}
                                {limitField("staging_limit_bytes")}
                                {numericPreferences
                                    .filter(
                                        ({ key }) => key === "upload_split_mib",
                                    )
                                    .map((definition) => (
                                        <NumericPreferenceField
                                            key={definition.key}
                                            definition={definition}
                                            value={draft[definition.key]}
                                            disabled={disabled}
                                            error={fieldErrors[definition.key]}
                                            onChange={(value) =>
                                                edit({
                                                    [definition.key]: value,
                                                })
                                            }
                                        />
                                    ))}
                            </SettingsCard>
                        </>
                    )}
                    {category === "regional" && (
                        <SettingsCard
                            title="Display time"
                            icon={Globe}
                            description="The same for every browser that opens this drive."
                        >
                            <SettingRow
                                label="Timezone"
                                labelFor="performance-timezone"
                                description="Used for dates and share expiry."
                                help={
                                    <p>
                                        Enter an IANA name, such as
                                        Asia/Kolkata, Europe/London or UTC.
                                        Summer time is applied to each date.
                                        Shared links expire in this timezone
                                        too.
                                    </p>
                                }
                            >
                                <TextInput
                                    id="performance-timezone"
                                    ref={timezoneField}
                                    value={draft.timezone}
                                    required
                                    autoComplete="off"
                                    autoCapitalize="off"
                                    spellCheck={false}
                                    disabled={disabled}
                                    description="Such as Europe/London or UTC."
                                    inputWrapperOrder={[
                                        "input",
                                        "error",
                                        "description",
                                    ]}
                                    error={fieldError(fieldErrors.timezone)}
                                    onChange={(event) =>
                                        edit({ timezone: event.target.value })
                                    }
                                />
                            </SettingRow>
                            <TimezonePreview zone={draft.timezone} />
                        </SettingsCard>
                    )}
                    <SettingsSaveBar
                        changes={demoMode ? [] : changes}
                        error={error}
                        conflict={conflict}
                        busy={busy}
                        refreshing={refreshing}
                        onDiscard={() => {
                            if (conflict) reloadSettings();
                            else loadValues(saved);
                        }}
                    />
                    {notice && (
                        <p className="performance-notice" role="status">
                            {notice}
                        </p>
                    )}
                </form>
            ) : (
                <>
                    <ErrorNotice message={error} />
                    <Button
                        className="secondary-button"
                        variant="default"
                        disabled={refreshing}
                        aria-busy={refreshing}
                        onClick={reloadSettings}
                    >
                        {refreshing ? (
                            <Spinner />
                        ) : (
                            <RefreshCw size={16} aria-hidden="true" />
                        )}
                        {refreshing ? "Refreshing…" : "Try Again"}
                    </Button>
                </>
            )}
            {category === "cache" && <ThumbnailSettings demoMode={demoMode} />}
        </section>
    );
}

import { TabsPanel } from "@ui-sdk/react/tabs";
import {
    resourceBytes as formatBytes,
    type PerformanceSnapshot,
} from "./performanceApi";

const TUNING_LABELS: Record<string, string> = {
    cache_memory_bytes: "Memory cache",
    cache_disk_bytes: "Disk cache",
    cache_min_free_bytes: "Cache free-space floor",
    staging_budget_bytes: "Upload staging budget",
    max_file_size: "Largest accepted file",
    min_free_bytes: "Upload free-space reserve",
    telegram_uploads_per_bot: "Uploads per bot",
    telegram_upload_pipeline: "Upload pipeline",
    telegram_request_limit: "Requests per account",
    telegram_media_per_bot: "Media operations per account",
    remote_download_concurrency: "Full-speed URL downloads",
    preload_max_jobs: "Concurrent preloads",
};

const TUNING_CATEGORIES = [
    {
        title: "Cache",
        keys: [
            "cache_memory_bytes",
            "cache_disk_bytes",
            "cache_min_free_bytes",
        ],
    },
    {
        title: "Upload staging",
        keys: ["staging_budget_bytes", "max_file_size", "min_free_bytes"],
    },
    {
        title: "Concurrent operations",
        keys: [
            "telegram_uploads_per_bot",
            "telegram_upload_pipeline",
            "telegram_request_limit",
            "telegram_media_per_bot",
            "remote_download_concurrency",
            "preload_max_jobs",
        ],
    },
] as const;

const TUNING_DESCRIPTIONS: Record<string, string> = {
    cache_memory_bytes: "Retained media blocks in TGDrive process memory",
    cache_disk_bytes:
        "Local disk reserved for preloaded files and media chunks",
    cache_min_free_bytes:
        "Safety margin preserved before cache eviction triggers",
    staging_budget_bytes: "Space to assemble and encrypt outbound uploads",
    max_file_size: "Largest single file supported by current staging capacity",
    min_free_bytes: "Unassigned disk floor protected from uploads",
    telegram_uploads_per_bot: "Parallel file uploads per bot connection",
    telegram_upload_pipeline: "Simultaneous chunk delivery pipelines",
    telegram_request_limit: "Safe API requests allowed per Telegram account",
    telegram_media_per_bot: "Concurrent Telegram media operations per account",
    remote_download_concurrency:
        "Full-speed URL imports running simultaneously",
    preload_max_jobs: "Background preload tasks running simultaneously",
};

export default function AutomaticTuningTab({
    tuning,
    current,
}: {
    tuning: PerformanceSnapshot["tuning"];
    current: boolean;
}) {
    const groups = tuning
        ? TUNING_CATEGORIES.map(({ title, keys }) => ({
              title,
              keys: keys.filter((key) => key in tuning.values),
          })).filter(({ keys }) => keys.length > 0)
        : [];
    const stale = !current;
    const hasValues = tuning && groups.length > 0;

    return (
        <TabsPanel value="tuning" keepMounted>
            <section
                className="performance-section tuning-section"
                aria-labelledby="automatic-tuning-heading"
            >
                <div className="performance-section-title">
                    <h3 id="automatic-tuning-heading">Automatic tuning</h3>
                    {hasValues && (
                        <span className="performance-summary-value">
                            {stale
                                ? "Last applied values"
                                : tuning.example
                                  ? "Example"
                                  : tuning.running
                                    ? "Active"
                                    : "Paused"}
                        </span>
                    )}
                </div>
                <p className="tuning-intro">
                    {!hasValues
                        ? "Waiting for a tuning report. You can still review your configured limits."
                        : tuning.example
                          ? "Sample values calculated from example server resources."
                          : stale
                            ? "Tuning readings are out of date. Showing the last applied limits."
                            : "Effective limits for cache, uploads, and concurrent work."}
                </p>
                {hasValues && (
                    <div className="tuning-groups">
                        {groups.map((group) => (
                            <div key={group.title} className="tuning-group">
                                <div className="tuning-group-header">
                                    <h4>{group.title}</h4>
                                    {group.title === "Cache" && (
                                        <a
                                            className="inline-link"
                                            href="/?view=settings&section=cache"
                                        >
                                            Cache settings
                                        </a>
                                    )}
                                    {group.title === "Upload staging" && (
                                        <a
                                            className="inline-link"
                                            href="/?view=settings&section=transfers"
                                        >
                                            Transfer limits
                                        </a>
                                    )}
                                </div>
                                <dl className="tuning-facts">
                                    {group.keys.map((key) => {
                                        const label = TUNING_LABELS[key];
                                        const val =
                                            key.endsWith("_bytes") ||
                                            key === "max_file_size"
                                                ? formatBytes(
                                                      tuning.values[key],
                                                  )
                                                : tuning.values[
                                                      key
                                                  ].toLocaleString();
                                        const reason = tuning.reasons[
                                            key
                                        ]?.replace(
                                            / \(\d+(?:\.\d+)?(?: GiB)?\)$/,
                                            "",
                                        );
                                        const detail =
                                            reason === "startup ceiling"
                                                ? null
                                                : reason ||
                                                  TUNING_DESCRIPTIONS[key];
                                        return (
                                            <div
                                                key={key}
                                                className="tuning-fact-item"
                                            >
                                                <dt>{label}</dt>
                                                <dd>{val}</dd>
                                                {detail && (
                                                    <dd className="tuning-fact-detail">
                                                        {detail}
                                                    </dd>
                                                )}
                                            </div>
                                        );
                                    })}
                                </dl>
                            </div>
                        ))}
                    </div>
                )}
            </section>
            {!tuning && (
                <nav
                    className="performance-tuning-links"
                    aria-label="Performance settings"
                >
                    <a
                        className="inline-link"
                        href="/?view=settings&section=cache"
                    >
                        Cache settings
                    </a>
                    <a
                        className="inline-link"
                        href="/?view=settings&section=transfers"
                    >
                        Transfer limits
                    </a>
                </nav>
            )}
        </TabsPanel>
    );
}

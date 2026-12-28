import { Tabs, TabsList, TabsTab } from "@ui-sdk/react/tabs";
import { useCallback, useRef, useState } from "react";
import { errorMessage } from "../../shared/api";
import { ErrorNotice, Spinner } from "../../shared/components";
import { formatTimestamp } from "../../shared/types";
import { isFresh, useFreshnessClock } from "../../shared/useFreshnessClock";
import { usePolledResource } from "../../shared/usePolledResource";
import AutomaticTuningTab from "./AutomaticTuningTab";
import "./Performance.css";
import "./PerformanceAccounts.css";
import PerformanceOverviewTab from "./PerformanceOverviewTab";
import ServerResourcesTab from "./ServerResourcesTab";
import TelegramAccountsTab from "./TelegramAccountsTab";
import { newestSharedSample, withEarlierSamples } from "./liveSnapshot";
import { performanceApi, type PerformanceSnapshot } from "./performanceApi";
import { sampleDeadline } from "./performanceReadings";

const LIVE_POLL_MS = 5000;

export default function PerformancePanel({
    maxFileSizeBytes,
    demoMode = false,
}: {
    maxFileSizeBytes?: number;
    demoMode?: boolean;
} = {}) {
    const [reading, setReading] = useState<{
        snapshot: PerformanceSnapshot;
        requestedAtMs: number;
    } | null>(null);
    const [lastReservationSampledAt, setLastReservationSampledAt] = useState<
        number | null
    >(null);
    const snapshot = reading?.snapshot;
    const [error, setError] = useState("");
    const [loading, setLoading] = useState(true);
    const [view, setView] = useState("server");
    const resourcesTab = useRef<HTMLButtonElement>(null);
    const accountsTab = useRef<HTMLButtonElement>(null);

    const loaded = useRef<PerformanceSnapshot>(undefined);
    const loadSnapshot = useCallback(async (signal: AbortSignal) => {
        const requestedAtMs = Date.now();
        try {
            const value = withEarlierSamples(
                loaded.current,
                await performanceApi.snapshot(
                    signal,
                    newestSharedSample(loaded.current),
                ),
            );
            if (signal.aborted) return false;
            loaded.current = value;
            setReading({ snapshot: value, requestedAtMs });
            const stats = value.management_stats;
            if (
                stats?.staging_reserved_bytes != null &&
                stats.staging_sampled_at != null
            ) {
                setLastReservationSampledAt(stats.staging_sampled_at);
            }
            setError("");
            return true;
        } catch (cause) {
            if (!signal.aborted)
                setError(
                    errorMessage(cause) ||
                        "Performance readings are unavailable.",
                );
            return false;
        } finally {
            if (!signal.aborted) setLoading(false);
        }
    }, []);
    usePolledResource(loadSnapshot, LIVE_POLL_MS);

    const reportedAt =
        snapshot?.reported_at ?? snapshot?.traffic?.at ?? snapshot?.server.at;
    const deadline = (
        sampledAt: number | null | undefined,
        maxAgeSeconds?: number,
    ) =>
        reading && reportedAt != null
            ? sampleDeadline(
                  reading.requestedAtMs,
                  reportedAt,
                  sampledAt,
                  maxAgeSeconds == null ? undefined : maxAgeSeconds * 1000,
              )
            : null;
    const usageStats = snapshot?.management_stats;

    const countersDeadline = deadline(
        snapshot?.server.sampled_at,
        snapshot?.server.stale_after_seconds,
    );
    const snapshotDeadline = deadline(reportedAt);
    const resourcesDeadline = deadline(
        snapshot?.resource_summary?.sampled_at ?? snapshot?.server.at,
    );
    const inventoryDeadline = deadline(
        snapshot?.drive_sampled_at ?? reportedAt,
    );
    const diagnosisDeadline = deadline(
        snapshot?.diagnosis?.sampled_at,
        snapshot?.diagnosis?.stale_after_seconds,
    );
    const tuningDeadline = deadline(
        snapshot?.tuning?.measurements?.sampled_at ?? reportedAt,
        3 * (snapshot?.tuning?.interval_seconds ?? 5),
    );
    const reservationsDeadline = deadline(
        usageStats?.staging_sampled_at ?? reportedAt,
    );
    const stagingDiskDeadline = deadline(
        usageStats?.disk_sampled_at ?? reportedAt,
    );
    const freshnessNow = useFreshnessClock([
        countersDeadline,
        snapshotDeadline,
        resourcesDeadline,
        inventoryDeadline,
        diagnosisDeadline,
        tuningDeadline,
        reservationsDeadline,
        stagingDiskDeadline,
    ]);

    const current = isFresh(countersDeadline, freshnessNow) && !error;
    const snapshotCurrent = isFresh(snapshotDeadline, freshnessNow) && !error;
    const resourcesCurrent = isFresh(resourcesDeadline, freshnessNow) && !error;
    const inventoryCurrent = isFresh(inventoryDeadline, freshnessNow) && !error;
    const diagnosisCurrent =
        isFresh(diagnosisDeadline, freshnessNow) &&
        !error &&
        snapshot?.diagnosis?.state !== "unavailable";
    const tuningCurrent = isFresh(tuningDeadline, freshnessNow) && !error;
    const reservationsCurrent =
        isFresh(reservationsDeadline, freshnessNow) && !error;
    const stagingDiskCurrent =
        isFresh(stagingDiskDeadline, freshnessNow) && !error;

    const drive = inventoryCurrent ? snapshot?.drive : undefined;
    const maxFileSize = tuningCurrent
        ? (snapshot?.tuning?.values.max_file_size ?? maxFileSizeBytes)
        : undefined;

    return (
        <Tabs
            className="performance-page page-body"
            id="performance"
            value={view}
            onValueChange={(value) => {
                if (value) setView(value);
            }}
        >
            <div className="performance-section-heading performance-toolbar">
                <TabsList
                    className="performance-view-tabs"
                    aria-label="Performance views"
                >
                    <TabsTab value="server">Overview</TabsTab>
                    <TabsTab
                        value="storage"
                        ref={resourcesTab}
                        aria-label="Server resources"
                    >
                        <span className="performance-wide-label">
                            Server resources
                        </span>
                        <span className="performance-phone-label">
                            Resources
                        </span>
                    </TabsTab>
                    <TabsTab value="tuning">Tuning</TabsTab>
                    <TabsTab value="telegram" ref={accountsTab}>
                        Accounts
                    </TabsTab>
                </TabsList>
                {snapshot && (
                    <details
                        className="performance-update"
                        data-stale={!snapshotCurrent}
                        open={!snapshotCurrent}
                    >
                        <summary>
                            {snapshotCurrent
                                ? "Live · every 5s"
                                : "Last loaded snapshot"}
                        </summary>
                        <span>{formatTimestamp(reportedAt)}</span>
                    </details>
                )}
            </div>
            {loading && (
                <p className="performance-loading" role="status">
                    <Spinner /> Loading server performance…
                </p>
            )}
            <ErrorNotice
                message={
                    error && snapshot
                        ? "Showing the last loaded snapshot. " + error
                        : error
                }
            />
            <TelegramAccountsTab
                snapshot={snapshot}
                snapshotCurrent={snapshotCurrent}
            />
            <PerformanceOverviewTab
                active={view === "server"}
                demoMode={demoMode}
                snapshot={snapshot}
                current={current}
                snapshotCurrent={snapshotCurrent}
                resourcesCurrent={resourcesCurrent}
                diagnosisCurrent={diagnosisCurrent}
                drive={drive}
                onAccounts={() => {
                    setView("telegram");
                    accountsTab.current?.focus();
                }}
                onResources={() => {
                    setView("storage");
                    resourcesTab.current?.focus();
                }}
            />
            <ServerResourcesTab
                snapshot={snapshot}
                error={error}
                snapshotCurrent={snapshotCurrent}
                resourcesCurrent={resourcesCurrent}
                reservationsCurrent={reservationsCurrent}
                stagingDiskCurrent={stagingDiskCurrent}
                lastReservationSampledAt={lastReservationSampledAt}
                maxFileSize={maxFileSize}
            />
            <AutomaticTuningTab
                tuning={snapshot?.tuning}
                current={tuningCurrent}
            />
        </Tabs>
    );
}

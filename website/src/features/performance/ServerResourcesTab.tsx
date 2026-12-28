import { TabsPanel } from "@ui-sdk/react/tabs";
import { ErrorNotice } from "../../shared/components";
import SettingHelp from "../../shared/SettingHelp";
import { formatTimestamp } from "../../shared/types";
import StreamMemoryFact from "./StreamMemoryFact";
import { UsageMeter } from "./UsageMeter";
import {
    resourceBytes as formatBytes,
    type PerformanceSnapshot,
} from "./performanceApi";
import { measuredNumber } from "./performanceReadings";

export default function ServerResourcesTab({
    snapshot,
    error,
    snapshotCurrent,
    resourcesCurrent,
    reservationsCurrent,
    stagingDiskCurrent,
    lastReservationSampledAt,
    maxFileSize,
}: {
    snapshot?: PerformanceSnapshot;
    error: string;
    snapshotCurrent: boolean;
    resourcesCurrent: boolean;
    reservationsCurrent: boolean;
    stagingDiskCurrent: boolean;
    lastReservationSampledAt: number | null;
    maxFileSize?: number;
}) {
    const cache = snapshot?.cache;
    const database = snapshot?.database;
    const usageStats = snapshot?.management_stats;
    const effectiveUsageError = error
        ? "Upload reservation readings are unavailable. " + error
        : usageStats?.staging_reserved_bytes === null
          ? "Upload reservation readings are unavailable."
          : snapshot && !usageStats
            ? "Upload reservation readings are unavailable."
            : "";
    const currentUsage =
        reservationsCurrent && !effectiveUsageError ? usageStats : undefined;
    const stagingDisk = stagingDiskCurrent ? usageStats : undefined;
    const memory = resourcesCurrent ? snapshot?.server.memory : undefined;
    const resourceSummary = resourcesCurrent
        ? snapshot?.resource_summary
        : undefined;
    const diskCapacity = resourcesCurrent
        ? (resourceSummary?.storage.data ?? snapshot?.server.disk.capacity)
        : undefined;
    const backingFree =
        diskCapacity?.backing.configured &&
        diskCapacity.backing.available &&
        diskCapacity.effective.available
            ? measuredNumber(diskCapacity.effective.free_bytes)
            : null;
    const visibleDisk = resourcesCurrent ? snapshot?.server.disk : undefined;
    const visibleDiskFree =
        visibleDisk?.available === false
            ? null
            : measuredNumber(visibleDisk?.free_bytes);
    const visibleDiskTotal =
        visibleDisk?.available === false
            ? null
            : measuredNumber(visibleDisk?.total_bytes);
    const stagingCapacity =
        stagingDisk?.disk_capacity ?? resourceSummary?.storage.cache;
    const stagingFilesystemFree = measuredNumber(
        stagingCapacity
            ? stagingCapacity.filesystem.free_bytes
            : stagingDisk?.free_disk_bytes,
    );
    const stagingFree =
        stagingCapacity?.backing.configured &&
        stagingCapacity.backing.available &&
        stagingCapacity.effective.available
            ? measuredNumber(stagingCapacity.effective.free_bytes)
            : null;
    // Without a configured backing check, the filesystem reading is the limit
    // TGDrive enforces, so show its headroom and say what it measures.
    const stagingHeadroom =
        stagingFree !== null || stagingCapacity?.backing.configured === false
            ? measuredNumber(stagingCapacity?.effective.headroom_bytes)
            : null;
    const visibleHeadroom =
        diskCapacity?.backing.configured === false
            ? measuredNumber(diskCapacity.effective.headroom_bytes)
            : null;
    let stagingFreeDetail = "No upload disk reading available.";
    if (stagingFree !== null) {
        stagingFreeDetail = "Space before the free-space reserve";
    } else if (stagingCapacity) {
        stagingFreeDetail = stagingCapacity.backing.configured
            ? "The configured disk did not return a reading."
            : "No host disk check configured.";
    }

    return (
        <TabsPanel
            value="storage"
            className="performance-storage-panel"
            keepMounted
        >
            <section
                className="performance-section"
                aria-labelledby="server-resource-heading"
            >
                <div className="performance-section-title">
                    <h3 id="server-resource-heading">Disk and caches</h3>
                </div>
                <div className="performance-resource-summary">
                    <div className="performance-cache-meter-grid">
                        {!database && snapshotCurrent && (
                            <UsageMeter
                                label="MongoDB catalog storage"
                                used={NaN}
                                total={NaN}
                                detail="MongoDB did not report its size"
                            />
                        )}
                        {database && (
                            <UsageMeter
                                label="MongoDB catalog storage"
                                used={
                                    snapshotCurrent ? database.used_bytes : NaN
                                }
                                total={database.volume_total_bytes || NaN}
                                unavailableLabel={
                                    snapshotCurrent
                                        ? formatBytes(database.used_bytes)
                                        : undefined
                                }
                                detail={
                                    snapshotCurrent
                                        ? formatBytes(database.index_bytes) +
                                          " of it is search and listing indexes"
                                        : undefined
                                }
                            />
                        )}
                        <UsageMeter
                            label="RAM cache"
                            used={
                                snapshotCurrent && cache
                                    ? cache.memory.bytes
                                    : NaN
                            }
                            total={cache?.memory.effective_max_bytes ?? NaN}
                            detail={
                                cache?.memory.effective_max_bytes === 0
                                    ? "Disabled"
                                    : "Retained media; part of TGDrive process memory"
                            }
                        />
                        <UsageMeter
                            label="Disk cache"
                            used={
                                snapshotCurrent && cache?.disk.available
                                    ? cache.disk.bytes
                                    : NaN
                            }
                            total={cache?.disk.max_bytes ?? NaN}
                            detail={
                                !cache?.disk.available
                                    ? "Unavailable"
                                    : cache.disk.max_bytes === 0
                                      ? "Disabled"
                                      : "Disposable copies; originals stay in Telegram"
                            }
                        />
                    </div>
                    <div className="performance-disk-readings">
                        <div
                            className="performance-usage"
                            data-storage="effective"
                        >
                            <div>
                                <span>Verified free disk space</span>
                                <strong>
                                    {backingFree === null
                                        ? "Unavailable"
                                        : formatBytes(backingFree)}
                                </strong>
                            </div>
                            <small>
                                {!resourcesCurrent
                                    ? "No current disk reading."
                                    : backingFree === null
                                      ? diskCapacity?.backing.configured
                                          ? "The configured disk did not return a reading."
                                          : "No host disk check configured."
                                      : (diskCapacity!.effective
                                            .headroom_bytes === null
                                            ? "Reserve headroom unavailable."
                                            : formatBytes(
                                                  diskCapacity!.effective
                                                      .headroom_bytes,
                                              ) + " available after reserve.") +
                                        " Uses the filesystem and configured disk readings."}
                            </small>
                        </div>
                        {backingFree === null && visibleDiskFree !== null && (
                            <div
                                className="performance-usage"
                                data-storage="filesystem"
                            >
                                <div>
                                    <span>Filesystem visible to TGDrive</span>
                                    <strong>
                                        {formatBytes(visibleDiskFree)} free
                                        {visibleDiskTotal !== null &&
                                            " of " +
                                                formatBytes(visibleDiskTotal)}
                                    </strong>
                                </div>
                                <small>
                                    {visibleHeadroom !== null &&
                                        formatBytes(visibleHeadroom) +
                                            " available after reserve. "}
                                    Reported by the container or operating
                                    system.
                                </small>
                            </div>
                        )}
                    </div>
                </div>
                {diskCapacity?.backing.configured && (
                    <div
                        className="performance-capacity-readings"
                        role="group"
                        aria-label="Storage capacity measurements"
                    >
                        <dl className="performance-facts">
                            <div>
                                <dt>Configured disk free</dt>
                                <dd>
                                    {diskCapacity.backing.available &&
                                    diskCapacity.backing.free_bytes !== null
                                        ? formatBytes(
                                              diskCapacity.backing.free_bytes,
                                          )
                                        : "Unavailable"}
                                </dd>
                            </div>
                            <div>
                                <dt>Free after reserve</dt>
                                <dd>
                                    {diskCapacity.effective.available &&
                                    diskCapacity.effective.headroom_bytes !==
                                        null
                                        ? formatBytes(
                                              diskCapacity.effective
                                                  .headroom_bytes,
                                          )
                                        : "Unavailable"}
                                </dd>
                            </div>
                        </dl>
                        {!diskCapacity.effective.available && (
                            <p className="settings-help" role="status">
                                New writes are unavailable because required
                                storage capacity could not be measured.
                            </p>
                        )}
                    </div>
                )}
                <p className="performance-cache-link">
                    <a className="inline-link" href="/?view=preloads">
                        View cached files
                    </a>
                    {snapshotCurrent && cache?.file_counts && (
                        <span>
                            {cache.file_counts.ready} ready ·{" "}
                            {cache.file_counts.partial} partial
                        </span>
                    )}
                </p>
            </section>
            <section
                className="performance-section performance-staging"
                aria-labelledby="staging-heading"
            >
                <div className="performance-section-title performance-staging-title">
                    <h3 id="staging-heading">Temporary upload storage</h3>
                    <a
                        className="inline-link"
                        href="/?view=settings&section=transfers"
                    >
                        Transfer limits
                    </a>
                </div>
                <p className="performance-sample-time">
                    {!snapshot && !error
                        ? "Loading upload reservations…"
                        : lastReservationSampledAt != null
                          ? "Upload reservations checked " +
                            formatTimestamp(lastReservationSampledAt)
                          : "Upload reservation figures unavailable"}
                </p>
                <ErrorNotice message={effectiveUsageError} />
                <div className="performance-staging-layout">
                    <UsageMeter
                        label="Upload staging reservations"
                        used={currentUsage?.staging_reserved_bytes ?? NaN}
                        total={currentUsage?.staging_budget_bytes ?? NaN}
                        detail="Shared by browser uploads, imports, and archive jobs."
                    />
                    <dl className="performance-facts performance-memory-details">
                        <div>
                            <dt>Verified free disk space</dt>
                            <dd>
                                {stagingFree === null
                                    ? "Unavailable"
                                    : formatBytes(stagingFree)}
                            </dd>
                            <dd>{stagingFreeDetail}</dd>
                        </div>
                        <div>
                            <dt>Available after reserve</dt>
                            <dd>
                                {stagingHeadroom === null
                                    ? "Unavailable"
                                    : formatBytes(stagingHeadroom)}
                            </dd>
                            <dd>
                                {stagingHeadroom !== null &&
                                    stagingFree === null &&
                                    "On the filesystem visible to TGDrive. "}
                                Outstanding upload reservations are separate
                            </dd>
                        </div>
                        <div>
                            <dt>Maximum file size</dt>
                            <dd>
                                {typeof maxFileSize === "number"
                                    ? formatBytes(maxFileSize)
                                    : "Unavailable"}
                            </dd>
                        </div>
                    </dl>
                </div>
            </section>
            <section
                className="performance-section"
                aria-labelledby="resource-detail-heading"
            >
                <h3 id="resource-detail-heading">Server diagnostics</h3>
                <div className="performance-resource-details">
                    <section
                        aria-labelledby="memory-cache-heading"
                        className="performance-detail-note"
                    >
                        <h4 id="memory-cache-heading">
                            Memory and cache details
                        </h4>
                        <dl className="performance-facts performance-memory-details">
                            <div>
                                <dt>TGDrive process</dt>
                                <dd>
                                    {resourcesCurrent &&
                                    typeof snapshot?.server
                                        .process_rss_bytes === "number"
                                        ? formatBytes(
                                              snapshot.server.process_rss_bytes,
                                          )
                                        : "Unavailable"}
                                </dd>
                                {resourcesCurrent && snapshot && (
                                    <dd>
                                        Part of server memory · peak{" "}
                                        {formatBytes(
                                            snapshot.server
                                                .process_peak_rss_bytes,
                                        )}
                                    </dd>
                                )}
                            </div>
                            <div>
                                <dt>Available to the operating system</dt>
                                <dd>
                                    {typeof memory?.MemAvailable === "number"
                                        ? formatBytes(memory.MemAvailable)
                                        : "Unavailable"}
                                </dd>
                                <dd>
                                    {typeof memory?.MemTotal === "number"
                                        ? "Visible system total " +
                                          formatBytes(memory.MemTotal)
                                        : "Visible system memory is unavailable"}
                                </dd>
                            </div>
                            <StreamMemoryFact
                                scratch={
                                    snapshotCurrent ? cache?.scratch : undefined
                                }
                            />
                            <div>
                                <dt>RAM cache lookups</dt>
                                <dd>
                                    {snapshotCurrent && cache
                                        ? `${cache.memory.hits.toLocaleString()} hits · ${cache.memory.misses.toLocaleString()} misses`
                                        : "Unavailable"}
                                </dd>
                                <dd>
                                    Block lookups, including preloading; not a
                                    bandwidth-saving percentage
                                </dd>
                            </div>
                        </dl>
                    </section>
                    <section
                        className="performance-detail-note"
                        aria-labelledby="measurement-scope-heading"
                    >
                        <h4 id="measurement-scope-heading">
                            Resource measurements
                            <SettingHelp label="Resource measurements">
                                <p>
                                    Measurements describe this server's visible
                                    container, operating system or VM. They do
                                    not establish physical-host capacity. Free
                                    after reserve is separate from outstanding
                                    upload reservations.
                                </p>
                            </SettingHelp>
                        </h4>
                        <dl className="performance-facts performance-memory-details">
                            <div>
                                <dt>Assigned CPU capacity</dt>
                                <dd>
                                    {resourceSummary?.cpu.capacity_cores != null
                                        ? resourceSummary.cpu.capacity_cores.toLocaleString() +
                                          " CPU equivalents"
                                        : "Unavailable"}
                                </dd>
                                <dd>
                                    {resourceSummary?.cpu.scope === "cgroup"
                                        ? "Container CPU allocation"
                                        : resourceSummary?.cpu.scope ===
                                            "affinity"
                                          ? "CPUs available to this process"
                                          : resourceSummary?.cpu.scope ===
                                              "host"
                                            ? "CPU visible to the operating system"
                                            : "CPU scope unavailable"}
                                </dd>
                            </div>
                            <div>
                                <dt>Available to TGDrive</dt>
                                <dd>
                                    {resourceSummary?.memory.available_bytes !=
                                    null
                                        ? formatBytes(
                                              resourceSummary.memory
                                                  .available_bytes,
                                          )
                                        : "Unavailable"}
                                </dd>
                                <dd>
                                    {resourceSummary?.memory.scope === "cgroup"
                                        ? "Container and visible system headroom"
                                        : resourceSummary?.memory.scope ===
                                            "host"
                                          ? "Operating system or VM headroom"
                                          : "Scope unavailable"}
                                </dd>
                            </div>
                            <div>
                                <dt>Memory reference for automatic limits</dt>
                                <dd>
                                    {resourceSummary?.memory.limit_bytes != null
                                        ? formatBytes(
                                              resourceSummary.memory
                                                  .limit_bytes,
                                          )
                                        : "Unavailable"}
                                </dd>
                                <dd>
                                    {resourceSummary?.memory.limit_source ===
                                    "proc_meminfo"
                                        ? "Uses the memory reported by Linux to size caches and stream buffers."
                                        : resourceSummary?.memory
                                                .limit_source === "cgroup_v1" ||
                                            resourceSummary?.memory
                                                .limit_source === "cgroup_v2"
                                          ? "Uses the container memory limit to size caches and stream buffers."
                                          : "Used to size caches and stream buffers."}
                                </dd>
                            </div>
                            <div>
                                <dt>Host disk check</dt>
                                <dd>
                                    {!resourcesCurrent
                                        ? "Unavailable"
                                        : resourceSummary?.storage.data.backing
                                                .configured
                                          ? resourceSummary.storage.data.backing
                                                .available
                                              ? "Available"
                                              : "Unavailable"
                                          : "Not configured"}
                                </dd>
                            </div>
                        </dl>
                    </section>
                </div>
                <section
                    aria-labelledby="filesystem-measurement-heading"
                    className="performance-detail-note"
                >
                    <h4 id="filesystem-measurement-heading">
                        Filesystem measurement details
                    </h4>
                    <dl className="performance-facts performance-memory-details">
                        <div>
                            <dt>Total space</dt>
                            <dd>
                                {!visibleDisk || visibleDisk.available === false
                                    ? "Unavailable"
                                    : formatBytes(visibleDisk.total_bytes)}
                            </dd>
                        </div>
                        <div>
                            <dt>Used space</dt>
                            <dd>
                                {!visibleDisk || visibleDisk.available === false
                                    ? "Unavailable"
                                    : formatBytes(visibleDisk.used_bytes)}
                            </dd>
                        </div>
                        <div>
                            <dt>Free space</dt>
                            <dd>
                                {!visibleDisk || visibleDisk.available === false
                                    ? "Unavailable"
                                    : formatBytes(visibleDisk.free_bytes)}
                            </dd>
                        </div>
                        <div>
                            <dt>Free on the upload filesystem</dt>
                            <dd>
                                {stagingFilesystemFree === null
                                    ? "Unavailable"
                                    : formatBytes(stagingFilesystemFree)}
                            </dd>
                        </div>
                    </dl>
                    <p className="settings-help">
                        These are the filesystem measurements visible to
                        TGDrive. A container or VM may report a different
                        capacity from its host disk.
                    </p>
                </section>
            </section>
        </TabsPanel>
    );
}

import { TabsPanel } from "@ui-sdk/react/tabs";
import { historyDuration } from "./MetricChart";
import {
    resourceBytes as formatBytes,
    type LoadSample,
    type PerformanceSnapshot,
} from "./performanceApi";

/** Charts show a recent continuous window, never a line across a polling gap. */
export function recentSamples<T extends { at: number }>(
    samples: T[],
    seconds = 300,
): T[] {
    const end = samples.at(-1)?.at;
    if (end === undefined || !Number.isFinite(end)) return [];
    let start = samples.length - 1;
    while (start > 0) {
        const current = samples[start];
        const previous = samples[start - 1];
        if (!current || !previous) break;
        const gap = current.at - previous.at;
        if (
            !Number.isFinite(gap) ||
            gap <= 0 ||
            gap > 30 ||
            end - previous.at > seconds
        )
            break;
        start--;
    }
    return samples.slice(start);
}

export function queueWait(seconds: number | null | undefined): string {
    if (seconds === null || seconds === undefined || !Number.isFinite(seconds))
        return "Estimating…";
    if (seconds < 1) return "Less than 1s";
    if (seconds < 60) return "About " + Math.ceil(seconds) + "s";
    return "About " + Math.ceil(seconds / 60) + "m";
}

export function loadPoints(
    samples: LoadSample[],
    key: "active" | "queued",
    max: number,
): string {
    const valid = samples.filter(
        (sample) => Number.isFinite(sample[key]) && Number.isFinite(sample.at),
    );
    if (!valid.length) return "";
    const firstSample = valid[0];
    const lastSample = valid[valid.length - 1];
    if (!firstSample || !lastSample) return "";
    const first = firstSample.at;
    const duration = lastSample.at - first;
    return valid
        .map(
            (sample) =>
                (duration <= 0 ? 0 : ((sample.at - first) / duration) * 600) +
                "," +
                (120 - (Math.max(0, sample[key]) / Math.max(1, max)) * 110),
        )
        .join(" ");
}

export default function TelegramAccountsTab({
    snapshot,
    snapshotCurrent,
}: {
    snapshot?: PerformanceSnapshot;
    snapshotCurrent: boolean;
}) {
    const telegram = snapshot?.telegram;
    const history = recentSamples(telegram?.history || [], 300);
    const ceiling = Math.max(
        1,
        ...history.flatMap((sample) => [sample.active, sample.queued]),
    );
    const traffic = snapshot?.traffic;
    const downloads =
        telegram?.accounts.reduce(
            (sum, account) => sum + account.downloads,
            0,
        ) ?? 0;
    const uploads =
        telegram?.accounts.reduce((sum, account) => sum + account.uploads, 0) ??
        0;
    const hasTelegramActivity = history.some(
        (sample) => sample.active > 0 || sample.queued > 0,
    );
    const trafficHistory = traffic?.history || [];
    const firstTraffic = trafficHistory[0];
    const lastTraffic = trafficHistory.at(-1);
    const recentErrors =
        firstTraffic && lastTraffic && trafficHistory.length >= 2
            ? Math.max(0, lastTraffic.errors - firstTraffic.errors)
            : null;
    const waiting =
        telegram?.accounts.filter(
            (account) =>
                Math.max(
                    account.cooldown_seconds,
                    account.requests?.cooldown_seconds || 0,
                ) > 0,
        ).length ?? 0;
    const accountCount = telegram?.accounts.length ?? 0;
    const queueFull = Boolean(
        telegram &&
        telegram.max_queue > 0 &&
        telegram.queued >= telegram.max_queue * 0.8,
    );
    const health: "ok" | "degraded" | "failing" =
        !snapshotCurrent || !accountCount || waiting === accountCount
            ? "failing"
            : recentErrors || waiting || queueFull
              ? "degraded"
              : "ok";
    const healthDetail = !snapshotCurrent
        ? ""
        : [
              !accountCount
                  ? "No Telegram accounts reporting"
                  : waiting
                    ? waiting +
                      " of " +
                      accountCount +
                      (accountCount === 1 ? " account" : " accounts") +
                      " in a Telegram flood wait"
                    : "All Telegram accounts ready",
              recentErrors === null
                  ? "recent request error history unavailable"
                  : recentErrors
                    ? recentErrors +
                      " failed " +
                      (recentErrors === 1 ? "request" : "requests") +
                      " in the last few minutes"
                    : "no recent failed requests",
              queueFull ? "Telegram queue nearly full" : "",
              traffic
                  ? traffic.errors.toLocaleString() + " failed this session"
                  : "",
          ]
              .filter(Boolean)
              .join(" · ");

    return (
        <TabsPanel
            value="telegram"
            keepMounted
            className="performance-accounts-grid"
        >
            <section
                className="performance-health"
                data-health={health}
                aria-label="Account and request status"
            >
                <strong>
                    {health === "ok"
                        ? "Accounts ready"
                        : health === "degraded"
                          ? "Waits or request errors observed"
                          : !snapshotCurrent || !accountCount
                            ? "Accounts or readings unavailable"
                            : "All accounts waiting"}
                </strong>
                <span>{healthDetail}</span>
            </section>
            <section
                className="performance-section performance-account-section performance-account-capacity"
                aria-labelledby="account-load-heading"
            >
                <div className="performance-account-heading">
                    <h3 id="account-load-heading">Account capacity</h3>
                    <section
                        className="performance-overview-status"
                        aria-label="Live Telegram activity"
                    >
                        {!snapshotCurrent || !telegram ? (
                            <span>Unavailable</span>
                        ) : uploads === 0 &&
                          downloads === 0 &&
                          telegram.queued === 0 ? (
                            <span>No active or waiting requests</span>
                        ) : (
                            <>
                                <span>
                                    <strong>{uploads}</strong> uploading
                                </span>
                                <span>
                                    <strong>{downloads}</strong> downloading
                                    from Telegram
                                </span>
                                <span>
                                    <strong>{telegram.queued}</strong> waiting
                                </span>
                            </>
                        )}
                    </section>
                </div>

                {snapshotCurrent && telegram && telegram.accounts.length ? (
                    <div className="performance-table-wrap performance-account-list">
                        <table
                            className="performance-table"
                            role="table"
                            aria-labelledby="account-load-heading"
                        >
                            <thead role="rowgroup">
                                <tr role="row">
                                    <th scope="col" role="columnheader">
                                        Account
                                    </th>
                                    <th scope="col" role="columnheader">
                                        Provider waits
                                    </th>
                                    <th scope="col" role="columnheader">
                                        Media operations
                                    </th>
                                    <th scope="col" role="columnheader">
                                        Part requests
                                    </th>
                                    <th scope="col" role="columnheader">
                                        Origin bytes
                                    </th>
                                    <th scope="col" role="columnheader">
                                        Pacing
                                    </th>
                                </tr>
                            </thead>
                            <tbody role="rowgroup">
                                {telegram.accounts.map((account) => (
                                    <tr key={account.name} role="row">
                                        <th scope="row" role="rowheader">
                                            {account.name}
                                            <small>
                                                {account.kind === "user"
                                                    ? "Premium account"
                                                    : "Storage bot"}
                                            </small>
                                        </th>
                                        <td
                                            role="cell"
                                            className="performance-account-waits"
                                        >
                                            <span
                                                className="performance-account-label"
                                                aria-hidden="true"
                                            >
                                                Provider waits
                                            </span>
                                            {Math.max(
                                                account.cooldown_seconds,
                                                account.requests
                                                    ?.cooldown_seconds || 0,
                                            ) > 0
                                                ? queueWait(
                                                      Math.max(
                                                          account.cooldown_seconds,
                                                          account.requests
                                                              ?.cooldown_seconds ||
                                                              0,
                                                      ),
                                                  )
                                                : "No pause reported"}
                                            <small>
                                                {account.requests
                                                    ? account.requests.floods +
                                                      " waits observed"
                                                    : ""}
                                            </small>
                                        </td>
                                        <td role="cell">
                                            <span
                                                className="performance-account-label"
                                                aria-hidden="true"
                                            >
                                                Media operations
                                            </span>
                                            {account.uploads} upload ·{" "}
                                            {account.downloads} download
                                            <small>
                                                Combined limit{" "}
                                                {account.combined_limit}
                                            </small>
                                            {account.combined_limit > 0 && (
                                                <meter
                                                    className="performance-account-meter"
                                                    min={0}
                                                    max={account.combined_limit}
                                                    value={
                                                        account.uploads +
                                                        account.downloads
                                                    }
                                                    aria-label={
                                                        "Media operations for " +
                                                        account.name
                                                    }
                                                    aria-valuetext={`${account.uploads + account.downloads} active of ${account.combined_limit} configured`}
                                                />
                                            )}
                                        </td>
                                        <td role="cell">
                                            <span
                                                className="performance-account-label"
                                                aria-hidden="true"
                                            >
                                                Part requests
                                            </span>
                                            {account.requests
                                                ? account.requests.active +
                                                  " active / " +
                                                  account.requests
                                                      .effective_limit +
                                                  " limit"
                                                : "Unavailable"}
                                            <small>
                                                {account.requests
                                                    ? account.requests.queued +
                                                      " requests waiting"
                                                    : "No request sample"}
                                            </small>
                                            {account.requests &&
                                                account.requests
                                                    .effective_limit > 0 && (
                                                    <meter
                                                        className="performance-account-meter"
                                                        min={0}
                                                        max={
                                                            account.requests
                                                                .effective_limit
                                                        }
                                                        value={
                                                            account.requests
                                                                .active
                                                        }
                                                        aria-label={
                                                            "Part requests for " +
                                                            account.name
                                                        }
                                                        aria-valuetext={`${account.requests.active} active of ${account.requests.effective_limit} effective limit`}
                                                    />
                                                )}
                                        </td>
                                        <td role="cell">
                                            <span
                                                className="performance-account-label"
                                                aria-hidden="true"
                                            >
                                                Origin bytes
                                            </span>
                                            {typeof account.requests
                                                ?.upload_bytes === "number" ? (
                                                <>
                                                    {formatBytes(
                                                        account.requests
                                                            .upload_bytes,
                                                    )}{" "}
                                                    uploaded
                                                    <small>
                                                        {typeof account.requests
                                                            .download_bytes ===
                                                        "number"
                                                            ? formatBytes(
                                                                  account
                                                                      .requests
                                                                      .download_bytes,
                                                              )
                                                            : "Unavailable"}{" "}
                                                        downloaded
                                                    </small>
                                                </>
                                            ) : (
                                                "Unavailable"
                                            )}
                                        </td>
                                        <td role="cell">
                                            <span
                                                className="performance-account-label"
                                                aria-hidden="true"
                                            >
                                                Pacing
                                            </span>
                                            {account.requests
                                                ? account.requests.effective_parts_per_second.toFixed(
                                                      1,
                                                  ) + " / second"
                                                : "—"}
                                            <small>
                                                {account.requests
                                                    ? "Configured ceiling " +
                                                      account.requests
                                                          .configured_parts_per_second
                                                    : ""}
                                            </small>
                                        </td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>
                ) : (
                    <p className="performance-empty">
                        {snapshotCurrent
                            ? "No account samples are available. Check Connections."
                            : "Account readings unavailable."}
                    </p>
                )}
            </section>
            <section
                className="performance-section performance-account-section"
                aria-labelledby="media-queue-heading"
            >
                <h3 id="media-queue-heading">Waiting for Telegram</h3>
                <p className="settings-help">
                    Demand reads have priority over background preparation.
                    Estimates change with workload and provider cooldowns.
                </p>
                {snapshotCurrent && telegram && telegram.queue.length ? (
                    <div
                        className="performance-table-wrap"
                        tabIndex={0}
                        role="region"
                        aria-label="Telegram queue; scroll horizontally for more columns"
                    >
                        <table className="performance-table">
                            <thead>
                                <tr>
                                    <th>Position</th>
                                    <th>Work</th>
                                    <th>Priority</th>
                                    <th>Waiting</th>
                                    <th>Estimated wait</th>
                                </tr>
                            </thead>
                            <tbody>
                                {telegram.queue.map((entry, index) => (
                                    <tr
                                        key={
                                            (entry.request_id || "queue") +
                                            index
                                        }
                                    >
                                        <td>{entry.position}</td>
                                        <td>
                                            {entry.operation === "download"
                                                ? "Download"
                                                : "Upload"}
                                        </td>
                                        <td>
                                            {entry.priority === "preload"
                                                ? "Background"
                                                : "Demand"}
                                        </td>
                                        <td>
                                            {Math.floor(entry.waiting_seconds)}s
                                        </td>
                                        <td>
                                            {queueWait(
                                                entry.estimated_wait_seconds,
                                            )}
                                        </td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>
                ) : (
                    <p className="performance-empty">
                        {snapshotCurrent
                            ? "No origin operations are waiting."
                            : "Unavailable"}
                    </p>
                )}
            </section>
            <section
                className="performance-section performance-account-section"
                aria-labelledby="recent-load-heading"
            >
                <h3 id="recent-load-heading">Recent Telegram load</h3>
                {history.length >= 2 &&
                history[0] &&
                history[history.length - 1] &&
                hasTelegramActivity ? (
                    <>
                        <p className="settings-help">
                            0–{ceiling} simultaneous operations ·{" "}
                            {historyDuration(
                                (history[history.length - 1]?.at ?? 0) -
                                    history[0].at,
                            )}{" "}
                            of sampled activity
                        </p>
                        <div className="performance-plot-legend">
                            <span>Active operations</span>
                            <span>Queued operations</span>
                        </div>
                        <svg
                            className="performance-load-plot"
                            role="img"
                            aria-label={
                                "Recent Telegram load, peak " +
                                ceiling +
                                " concurrent operations"
                            }
                            viewBox="0 0 600 130"
                            preserveAspectRatio="none"
                        >
                            <path
                                d="M0 120H600"
                                className="performance-plot-axis"
                            />
                            <polyline
                                points={loadPoints(history, "active", ceiling)}
                                className="performance-plot-active"
                            />
                            <polyline
                                points={loadPoints(history, "queued", ceiling)}
                                className="performance-plot-queued"
                            />
                        </svg>
                        <p className="settings-help">
                            Recent observations from this running process.{" "}
                            {snapshot?.history_scope ||
                                "Restart resets this operational history."}
                        </p>
                    </>
                ) : (
                    <p className="performance-empty">
                        {history.length < 2
                            ? "Not enough samples to show recent Telegram load."
                            : "Recorded samples show no Telegram operations."}
                    </p>
                )}
            </section>
        </TabsPanel>
    );
}

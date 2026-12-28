import { TabsPanel } from "@ui-sdk/react/tabs";
import {
    ArrowDownToLine,
    ArrowUpFromLine,
    Bot,
    ChartLine,
    ChevronRight,
    Hourglass,
    ListOrdered,
} from "lucide-react";
import SettingHelp from "../../shared/SettingHelp";
import { CONNECTIONS_URL } from "../settings/mainBot";
import {
    Card,
    COLORS,
    Facts,
    Key,
    Meter,
    Pill,
    StatusBanner,
    Tile,
    type Fact,
    type StatusItem,
    type Tone,
} from "./kit/Kit";
import { TimeChart, type ChartSeries } from "./kit/TimeChart";
import {
    resourceBytes as formatBytes,
    type AccountPerformance,
    type LoadSample,
    type PerformanceSnapshot,
} from "./performanceApi";
import { measuredNumber } from "./performanceReadings";
import "./TelegramTab.css";

type Telegram = PerformanceSnapshot["telegram"];

const QUEUE_ROWS = 20;

// These are not the colours of traffic, CPU or memory.
const LOAD: ChartSeries<LoadSample>[] = [
    {
        id: "active",
        label: "Running",
        color: "var(--icon)",
        get: (sample) => measuredNumber(sample.active),
    },
    {
        id: "queued",
        label: "Waiting",
        color: "var(--warning)",
        get: (sample) => measuredNumber(sample.queued),
    },
];

const count = (value: number, one: string, many = one + "s") =>
    value.toLocaleString() + " " + (value === 1 ? one : many);
const whole = (value: number) => Math.round(value).toLocaleString();

/** The recent continuous readings, never across a pause in the polling. */
export function recentSamples<T extends { at: number }>(
    samples: T[],
    seconds = 300,
): T[] {
    const end = samples.at(-1)?.at;
    if (end === undefined || !Number.isFinite(end)) return [];
    let start = samples.length - 1;
    while (start > 0) {
        const current = samples[start]!;
        const previous = samples[start - 1]!;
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

/** The top of the chart: whole, even and never below four. */
export function loadCeiling(samples: LoadSample[]): number {
    const most = Math.max(
        0,
        ...samples.flatMap((sample) => LOAD.map(({ get }) => get(sample) ?? 0)),
    );
    return Math.max(4, Math.ceil(most / 2) * 2);
}

/** A wait in words, or null when nobody can estimate it. */
export function queueWait(seconds: number | null | undefined): string | null {
    const wait = measuredNumber(seconds);
    if (wait === null) return null;
    if (wait < 1) return "less than 1 s";
    if (wait <= 60) return "about " + Math.ceil(wait) + " s";
    if (wait <= 3600) return "about " + Math.ceil(wait / 60) + " min";
    return "about " + Math.ceil(wait / 3600) + " hr";
}

const cooldown = ({ cooldown_seconds, requests }: AccountPerformance) =>
    Math.max(
        measuredNumber(cooldown_seconds) ?? 0,
        measuredNumber(requests?.cooldown_seconds) ?? 0,
    );

export function accountState(
    account: AccountPerformance,
    current: boolean,
): {
    state: "ready" | "working" | "paused" | "offline" | "unknown";
    label: string;
} {
    if (!current) return { state: "unknown", label: "Last known" };
    if (account.connected === false)
        return { state: "offline", label: "Not connected" };
    const wait = cooldown(account);
    if (wait > 0)
        return { state: "paused", label: "Paused, " + queueWait(wait) };
    if (!account.requests) return { state: "unknown", label: "No reading yet" };
    return account.uploads + account.downloads + account.requests.active > 0
        ? { state: "working", label: "Working" }
        : { state: "ready", label: "Ready" };
}

const TONES: Record<ReturnType<typeof accountState>["state"], Tone> = {
    ready: "ok",
    working: "busy",
    paused: "warn",
    offline: "warn",
    unknown: "quiet",
};

/** How the accounts are doing, most important first. */
export function telegramStatus(
    telegram: Telegram,
    current: boolean,
): StatusItem[] {
    if (!current)
        return [
            {
                id: "stale",
                tone: "quiet",
                title: "Waiting for a new reading",
                detail: "This page keeps checking by itself.",
            },
        ];
    const { accounts, queued, max_queue: places } = telegram;
    if (!accounts.length)
        return [
            {
                id: "none",
                tone: "warn",
                title: "No Telegram account is connected",
                detail: "TGDrive needs at least one bot to store files.",
                action: { label: "Open Connections", href: CONNECTIONS_URL },
            },
        ];
    const items: StatusItem[] = [];
    const offline = accounts.filter(({ connected }) => connected === false);
    if (offline.length)
        items.push({
            id: "offline",
            tone: "warn",
            title:
                offline.length === accounts.length
                    ? "Telegram is not connected"
                    : `${offline.length} of ${count(accounts.length, "account")} not connected`,
            detail: "TGDrive keeps trying to connect.",
            action: { label: "Open Connections", href: CONNECTIONS_URL },
        });
    const waits = accounts
        .filter(({ connected }) => connected !== false)
        .map(cooldown)
        .filter((wait) => wait > 0);
    const soonest = waits.length ? queueWait(Math.min(...waits)) : null;
    if (waits.length)
        items.push(
            waits.length === accounts.length
                ? {
                      id: "paused",
                      tone: "warn",
                      title:
                          accounts.length === 1
                              ? "Telegram paused your account"
                              : "Telegram paused all accounts",
                      detail: "Work continues by itself in " + soonest + ".",
                  }
                : {
                      id: "paused",
                      tone: "warn",
                      title: `Telegram paused ${waits.length} of ${accounts.length} accounts`,
                      detail:
                          "The others keep working. " +
                          (waits.length === 1
                              ? "The pause ends in "
                              : "The first pause ends in ") +
                          soonest +
                          ".",
                  },
        );
    if (places > 0 && queued >= places * 0.8)
        items.push({
            id: "queue",
            tone: "warn",
            title: "The waiting line is nearly full",
            detail: `${queued.toLocaleString()} of ${count(places, "place")} taken.`,
        });
    const unread = accounts.filter(
        (account) => accountState(account, true).state === "unknown",
    ).length;
    if (unread)
        items.push({
            id: "unread",
            tone: "quiet",
            title: "No reading from " + count(unread, "account") + " yet",
            action: { label: "Open Connections", href: CONNECTIONS_URL },
        });
    if (items.length) return items;
    const working = accounts.some(
        (account) => accountState(account, true).state === "working",
    );
    const failed = accounts.reduce(
        (sum, account) => sum + (account.requests?.failed ?? 0),
        0,
    );
    return [
        {
            id: "ready",
            tone: "ok",
            title: working ? "Telegram is working well" : "Telegram is ready",
            detail:
                "No account is paused. " +
                (failed
                    ? count(failed, "request") + " failed since the last start."
                    : "No request failed since the last start."),
        },
    ];
}

/** The numbers above the accounts. Null while there is no fresh reading. */
export function telegramTotals(telegram: Telegram, current: boolean) {
    if (!current) return null;
    const { accounts } = telegram;
    const sum = (get: (account: AccountPerformance) => number) =>
        accounts.reduce((total, account) => total + get(account), 0);
    return {
        accounts: accounts.length,
        ready: accounts.filter((account) =>
            ["ready", "working"].includes(accountState(account, true).state),
        ).length,
        uploading: sum(({ uploads }) => uploads),
        downloading: sum(({ downloads }) => downloads),
        places: sum(({ combined_limit: limit }) => limit),
        waiting: telegram.queued,
    };
}

export function accountFacts({
    name,
    kind,
    requests,
}: AccountPerformance): Fact[] {
    const facts = [
        // The card cuts a long name after one line.
        ...(name.length > 24 ? [{ label: "Full name", value: name }] : []),
        {
            label: "Type",
            value: kind === "user" ? "Premium account" : "Storage bot",
        },
    ];
    if (!requests) return facts;
    return [
        ...facts,
        {
            label: "Part requests",
            value: `${requests.active} of ${requests.effective_limit}`,
            detail: requests.queued ? requests.queued + " waiting" : null,
        },
        {
            label: "Pace",
            value:
                requests.effective_parts_per_second.toLocaleString(undefined, {
                    maximumFractionDigits: 1,
                }) + " parts/s",
            detail:
                requests.effective_parts_per_second <
                requests.configured_parts_per_second
                    ? "Slowed from " + requests.configured_parts_per_second
                    : null,
        },
        {
            label: "Pauses by Telegram",
            value: requests.floods.toLocaleString(),
        },
        {
            label: "Failed requests",
            value: requests.failed.toLocaleString(),
        },
    ];
}

function Account({
    account,
    current,
}: {
    account: AccountPerformance;
    current: boolean;
}) {
    const { name, combined_limit: limit, requests } = account;
    const { state, label } = accountState(account, current);
    const busy = current ? account.uploads + account.downloads : null;
    const moved = (value: unknown) => {
        const measured = current ? measuredNumber(value) : null;
        return measured === null ? undefined : formatBytes(measured);
    };
    return (
        <Card title={name} className="pf-account">
            <div className="pf-account-load">
                <p>
                    <Pill tone={TONES[state]}>{label}</Pill>
                    {busy !== null && (
                        <span>
                            <strong>{busy}</strong>
                            {limit > 0 ? ` of ${limit} busy` : " busy"}
                        </span>
                    )}
                </p>
                {busy !== null && limit > 0 ? (
                    <Meter
                        label={"Work of " + name}
                        total={limit}
                        parts={[
                            {
                                label: "Uploading",
                                value: account.uploads,
                                color: COLORS.sent,
                            },
                            {
                                label: "Downloading",
                                value: account.downloads,
                                color: COLORS.received,
                            },
                        ]}
                    />
                ) : (
                    <div className="pf-account-no-meter" />
                )}
            </div>
            <Key
                items={[
                    {
                        label: "Sent",
                        value: moved(requests?.upload_bytes),
                        color: COLORS.sent,
                    },
                    {
                        label: "Received",
                        value: moved(requests?.download_bytes),
                        color: COLORS.received,
                    },
                ]}
            />
            <details>
                <summary aria-label={"Details of " + name}>
                    <ChevronRight size={15} aria-hidden="true" />
                    Details
                </summary>
                <Facts
                    facts={accountFacts(
                        current ? account : { ...account, requests: null },
                    )}
                />
            </details>
        </Card>
    );
}

function Waiting({ queue }: { queue: Telegram["queue"] }) {
    const hidden = queue.length - QUEUE_ROWS;
    return (
        <Card title="Waiting line" icon={ListOrdered}>
            <table className="pf-queue">
                <thead>
                    <tr>
                        <th scope="col">Place</th>
                        <th scope="col">Work</th>
                        <th scope="col">Waiting for</th>
                        <th scope="col">Starts in</th>
                    </tr>
                </thead>
                <tbody>
                    {queue.slice(0, QUEUE_ROWS).map((entry, index) => (
                        <tr key={(entry.request_id || "work") + index}>
                            <td>{entry.position}</td>
                            <td>
                                {entry.operation === "download"
                                    ? "Download"
                                    : "Upload"}
                                {entry.priority === "preload" && (
                                    <small>In the background</small>
                                )}
                            </td>
                            <td>{Math.floor(entry.waiting_seconds)} s</td>
                            <td>
                                {queueWait(entry.estimated_wait_seconds) ??
                                    "not known"}
                            </td>
                        </tr>
                    ))}
                </tbody>
            </table>
            {hidden > 0 && (
                <p className="pf-note">
                    {"And " + hidden.toLocaleString() + " more."}
                </p>
            )}
        </Card>
    );
}

export default function TelegramTab({
    snapshot,
    snapshotCurrent: current,
}: {
    snapshot?: PerformanceSnapshot;
    snapshotCurrent: boolean;
}) {
    if (!snapshot) return <TabsPanel value="telegram" keepMounted />;
    const { telegram } = snapshot;
    const totals = telegramTotals(telegram, current);
    const history = recentSamples(telegram.history ?? []);
    const bar = (
        label: string,
        value: number | undefined,
        total: number | undefined,
        color?: string,
    ) =>
        value !== undefined && total ? (
            <Meter
                label={label}
                total={total}
                parts={[{ label, value, color }]}
            />
        ) : (
            <div className="pf-telegram-no-meter" />
        );

    return (
        <TabsPanel value="telegram" keepMounted>
            <div className="pf-stack pf-telegram">
                <StatusBanner
                    label="Telegram status"
                    items={telegramStatus(telegram, current)}
                />
                <div className="pf-tiles" role="group" aria-label="Right now">
                    <Tile
                        label="Accounts ready"
                        icon={Bot}
                        value={totals && totals.ready.toLocaleString()}
                        unit={
                            totals
                                ? "of " + totals.accounts.toLocaleString()
                                : undefined
                        }
                        empty="No reading"
                    >
                        {bar(
                            "Accounts ready",
                            totals?.ready,
                            totals?.accounts,
                            "var(--success)",
                        )}
                    </Tile>
                    <Tile
                        label="Uploading"
                        icon={ArrowUpFromLine}
                        color={COLORS.sent}
                        value={totals && totals.uploading.toLocaleString()}
                        empty="No reading"
                    >
                        {bar(
                            "Uploading",
                            totals?.uploading,
                            totals?.places,
                            COLORS.sent,
                        )}
                    </Tile>
                    <Tile
                        label="Downloading"
                        icon={ArrowDownToLine}
                        color={COLORS.received}
                        value={totals && totals.downloading.toLocaleString()}
                        empty="No reading"
                    >
                        {bar(
                            "Downloading",
                            totals?.downloading,
                            totals?.places,
                            COLORS.received,
                        )}
                    </Tile>
                    <Tile
                        label="Waiting"
                        icon={Hourglass}
                        value={totals && totals.waiting.toLocaleString()}
                        empty="No reading"
                    >
                        {bar(
                            "Waiting line",
                            totals?.waiting,
                            telegram.max_queue,
                            "var(--warning)",
                        )}
                    </Tile>
                </div>

                {telegram.accounts.length > 0 && (
                    <>
                        <h2 className="pf-telegram-heading">Accounts</h2>
                        <div className="pf-accounts">
                            {telegram.accounts.map((account, index) => (
                                <Account
                                    key={index + account.name}
                                    account={account}
                                    current={current}
                                />
                            ))}
                        </div>
                    </>
                )}

                <Card
                    title="Recent load"
                    icon={ChartLine}
                    aside={
                        <SettingHelp label="Recent load">
                            <p>
                                How many uploads and downloads with Telegram
                                were running and waiting in the last 5 minutes.
                                A restart clears this chart.
                            </p>
                        </SettingHelp>
                    }
                >
                    <Key items={LOAD} />
                    <TimeChart
                        label="Recent load"
                        description="Uploads and downloads with Telegram that were running and waiting. Missing readings are left as gaps."
                        samples={history}
                        series={LOAD}
                        maximum={loadCeiling(history)}
                        format={whole}
                        empty="The first readings appear in a few seconds."
                    />
                </Card>

                {current && telegram.queue.length > 0 && (
                    <Waiting queue={telegram.queue} />
                )}
            </div>
        </TabsPanel>
    );
}

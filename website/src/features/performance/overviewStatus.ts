import type { StatusItem } from "./kit/Kit";
import { diskReading } from "./diskReading";
import { resourceBytes, type PerformanceSnapshot } from "./performanceApi";
import { measuredNumber, megabits } from "./performanceReadings";

const count = (value: number, one: string, many = one + "s") =>
    value.toLocaleString() + " " + (value === 1 ? one : many);

export interface TransferCounts {
    active: number;
    queued: number;
    attention: number;
}

/** What the owner should know now, most important first. Only what a reading
 *  shows is listed: a wait that nobody measured is not guessed. */
export function overviewStatus({
    snapshot,
    transfers,
    current,
    resourcesCurrent,
    diagnosisCurrent,
    onAccounts,
    onServer,
}: {
    snapshot: PerformanceSnapshot;
    transfers: TransferCounts;
    current: boolean;
    resourcesCurrent: boolean;
    diagnosisCurrent: boolean;
    onAccounts: () => void;
    onServer: () => void;
}): StatusItem[] {
    const items: StatusItem[] = [];
    const running = [
        transfers.active ? transfers.active + " running" : "",
        transfers.queued ? transfers.queued + " queued" : "",
    ]
        .filter(Boolean)
        .join(", ");
    const openTransfers = { label: "Open Transfers", href: "/?view=activity" };
    if (transfers.attention)
        items.push({
            id: "transfers",
            tone: "warn",
            title:
                count(transfers.attention, "transfer") +
                (transfers.attention === 1
                    ? " needs attention"
                    : " need attention"),
            detail: running || "No other transfers are running.",
            action: openTransfers,
        });

    const disk = diskReading(snapshot, resourcesCurrent);
    if (disk.checkFailed)
        items.push({
            id: "disk",
            tone: "warn",
            title: "The disk check gave no answer",
            detail: "New uploads wait until free space can be measured.",
            action: { label: "View Server", onClick: onServer },
        });
    else if (disk.headroom === 0)
        items.push({
            id: "disk",
            tone: "warn",
            title: "The server disk is full",
            detail:
                (disk.free === null
                    ? ""
                    : resourceBytes(disk.free) + " free. ") +
                "TGDrive keeps this space for the server.",
            action: { label: "View Server", onClick: onServer },
        });

    const constraints =
        diagnosisCurrent && snapshot.diagnosis
            ? snapshot.diagnosis.constraints.filter(
                  ({ certainty }) => certainty === "observed",
              )
            : [];
    const observed = (code: string) =>
        constraints.find((constraint) => constraint.code === code);
    const accounts = current ? snapshot.telegram.accounts : [];
    const operations = current ? snapshot.telegram.queued : 0;
    const parts = accounts.reduce(
        (sum, account) => sum + (account.requests?.queued ?? 0),
        0,
    );
    const paused = accounts.filter(
        (account) =>
            (operations > 0 || (account.requests?.queued ?? 0) > 0) &&
            Math.max(
                account.cooldown_seconds,
                account.requests?.cooldown_seconds ?? 0,
            ) > 0,
    ).length;
    const telegram = [
        operations
            ? count(operations, "operation") + " queued"
            : parts
              ? count(parts, "part request") + " queued"
              : observed("telegram_queue")
                ? "Work was queued in the latest reading"
                : "",
        paused
            ? count(paused, "account") + " paused by Telegram"
            : observed("telegram_cooldown")
              ? "Telegram paused an account while work was queued"
              : "",
    ].filter(Boolean);
    if (telegram.length)
        items.push({
            id: "telegram",
            tone: paused || observed("telegram_cooldown") ? "warn" : "busy",
            title: "Waiting for Telegram",
            detail: telegram.join(", "),
            action: { label: "View Accounts", onClick: onAccounts },
        });

    const limits = (["upload", "download"] as const).flatMap((direction) => {
        const record = snapshot.bandwidth?.[direction];
        const limit = measuredNumber(record?.configured_bytes_per_second);
        return current && record?.waiting && limit
            ? [
                  (direction === "upload" ? "Upload" : "Download") +
                      " waiting at " +
                      megabits(limit),
              ]
            : [];
    });
    if (limits.length)
        items.push({
            id: "limits",
            tone: "busy",
            title: "Held back by your speed limit",
            detail: limits.join(", "),
            action: {
                label: "Change Limits",
                href: "/?view=settings&section=transfers",
            },
        });

    const buffers = observed("scratch_wait");
    if (buffers) {
        const streams = measuredNumber(
            buffers.evidence.find(({ name }) => name === "waiting_heads")
                ?.value,
        );
        items.push({
            id: "memory",
            tone: "busy",
            title: "Streams are waiting for memory",
            detail: streams
                ? count(streams, "stream") + " waiting for a read buffer"
                : "They start as soon as other streams finish reading.",
            action: { label: "View Server", onClick: onServer },
        });
    }
    const background = current
        ? (measuredNumber(snapshot.tuning?.background?.waiting) ?? 0)
        : 0;
    if (background)
        items.push({
            id: "background",
            tone: "quiet",
            title: "Background work is waiting its turn",
            detail:
                count(background, "job") +
                " will start when the server is less busy",
        });
    if (
        constraints.some(
            ({ code }) =>
                ![
                    "telegram_queue",
                    "telegram_cooldown",
                    "scratch_wait",
                ].includes(code),
        )
    )
        items.push({
            id: "other",
            tone: "busy",
            title: "Some work is waiting",
            detail: "The latest reading did not show what for.",
        });

    if (!transfers.attention && running)
        items.unshift({
            id: "transfers",
            tone: "busy",
            title:
                transfers.active === 0
                    ? "Transfers are queued"
                    : transfers.active === 1
                      ? "1 transfer in progress"
                      : transfers.active + " transfers in progress",
            detail: transfers.queued
                ? transfers.queued + " queued"
                : items.length
                  ? undefined
                  : diagnosisCurrent
                    ? "Nothing is waiting."
                    : undefined,
            action: openTransfers,
        });
    if (!items.length)
        items.push(
            current
                ? {
                      id: "ready",
                      tone: "ok",
                      title: "Everything is running well",
                      detail: diagnosisCurrent
                          ? "No transfers are running, and nothing is waiting."
                          : "No transfers are running.",
                  }
                : {
                      id: "stale",
                      tone: "quiet",
                      title: "Waiting for a new reading",
                      detail: "This page keeps checking by itself.",
                  },
        );
    return items;
}

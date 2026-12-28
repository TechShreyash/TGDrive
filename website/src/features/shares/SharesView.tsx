import { useCallback, useEffect, useRef, useState } from "react";
import { PasswordInput, Tooltip } from "@mantine/core";
import { Tabs, TabsList, TabsPanel, TabsTab } from "@ui-sdk/react/tabs";
import {
    Link,
    LockKeyhole,
    Copy,
    FolderOpen,
    Search,
    RefreshCw,
    Link2Off,
    Check,
    Clock,
    Pencil,
    Code,
} from "lucide-react";
import { api, errorMessage, request } from "../../shared/api";
import { copyText } from "../../shared/clipboard";
import { useManualRefresh } from "../../shared/useManualRefresh";
import { useTimezone } from "../../shared/useTimezone";
import {
    dateFormat,
    formatDate,
    formatTimestamp,
    formatDateTimeInput,
    dateTimeInputToISO,
    type Share,
} from "../../shared/types";
import { FileIcon, Spinner, ErrorNotice, Modal } from "../../shared/components";
import { embedUrl } from "./embedLinks";
import { downloadUrl, shareExpired, shareUrl } from "./shareLinks";
import "./SharesView.css";

export function shareCopyIssue(share: Share) {
    if (!share.id) return "Refresh Shared Links before managing this entry.";
    if (shareExpired(share)) return "This link has expired.";
    if (!share.copyable)
        return "Original link is unavailable; existing copies still work.";
    return "";
}
const HOUR = 3_600_000;
const DAY = 24 * HOUR;
/** What an owner needs to know about the expiry date at a glance. */
export function expiryNotice(share: Share, now = Date.now()) {
    if (share.expires_at == null) return { state: "none", text: "No expiry" };
    const left = shareExpiryTime(share) - now;
    const date = formatDate(share.expires_at);
    if (left <= 0) return { state: "ended", text: "Expired " + date };
    if (!(left <= 3 * DAY)) return { state: "later", text: date };
    const count = Math.floor(left / (left >= DAY ? DAY : HOUR));
    const unit = (left >= DAY ? "day" : "hour") + (count === 1 ? "" : "s");
    return {
        state: "soon",
        text: count ? `${count} ${unit} left` : "Under 1 hour left",
    };
}
function shareExpiryTime(share: Share) {
    return new Date(
        typeof share.expires_at === "number"
            ? share.expires_at * 1000
            : (share.expires_at ?? ""),
    ).getTime();
}
/** Same item, same link name, same day: only the time tells them apart. */
const lookAlike = (share: Share) =>
    JSON.stringify([
        share.path,
        share.name,
        share.label,
        formatDate(share.created_at),
    ]);
const opensUnit = (share: Share) =>
    share.open_count === 1 ? " open" : " opens";
function opensDescription(share: Share) {
    return share.opens_since
        ? "Counted since " + formatTimestamp(share.opens_since)
        : "Counting starts with the next open";
}
function expiryDescription(share: Share) {
    return share.expires_at == null
        ? "No expiry"
        : `${shareExpired(share) ? "Expired" : "Expires"} ${formatTimestamp(share.expires_at)}`;
}
function shareDescription(share: Share) {
    return [
        share.name || "Shared Item",
        share.label,
        share.password_required && "Password protected",
        expiryDescription(share),
        "Created " + formatTimestamp(share.created_at),
    ]
        .filter(Boolean)
        .join(". ");
}
const SHARES_PAGE = 100;

/** Find where a shared item is now, without reading every share when it stayed. */
export async function currentShareLocation(
    share: Share,
    signal: AbortSignal,
): Promise<Share | undefined> {
    if (share.folder_path && share.node_id) {
        const { folder_path: parent_id, node_id: around } = share;
        try {
            const page = await api.nodes(
                { parent_id, around, limit: 1 },
                signal,
            );
            if (page.items.some((item) => item.id === around)) return share;
        } catch {
            if (signal.aborted) return undefined;
            // The item moved, or its folder is gone. The full list knows.
        }
    }
    return (await api.shares(signal)).shares.find((row) => row.id === share.id);
}
type LinkKind = NonNullable<Share["kind"]>;
const KINDS = [
    { kind: "share", name: "Share Link" },
    { kind: "download", name: "Download Link" },
] as const;
const FILTERS = [
    { value: "active", name: "Active" },
    { value: "expired", name: "Expired" },
    { value: "all", name: "All" },
] as const;
const kindName = (kind: LinkKind) =>
    kind === "download" ? "Download Link" : "Share Link";

export default function SharesView({
    refresh,
    onError,
    onChange,
    onLocate,
    onBrowseFiles,
    onNotice,
    onClearSearch,
    query = "",
}: {
    refresh: number;
    onError: (message: string) => void;
    onChange: () => void;
    onLocate: (share: Share) => void;
    onBrowseFiles: () => void;
    onNotice?: (message: string, error?: boolean) => void;
    onClearSearch: () => void;
    query?: string;
}) {
    const [shares, setShares] = useState<Share[]>([]);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState("");
    const [filter, setFilter] = useState<"active" | "expired" | "all">(
        "active",
    );
    const [kind, setKind] = useState<LinkKind>("share");
    const { timezone } = useTimezone();
    const [limit, setLimit] = useState(SHARES_PAGE);
    useEffect(() => setLimit(SHARES_PAGE), [filter, kind, query]);
    const list = useRef<HTMLUListElement>(null);
    const generation = useRef(0);
    const filterControls = useRef<HTMLDivElement>(null);
    const getActiveFilter = useCallback(
        () =>
            filterControls.current?.querySelector<HTMLButtonElement>(
                '[aria-pressed="true"]',
            ) ?? null,
        [],
    );
    const { refreshing, run } = useManualRefresh(onNotice);
    const [busy, setBusy] = useState<{
        id: string;
        action: "copy" | "embed" | "revoke";
    } | null>(null);
    const [copied, setCopied] = useState("");
    const [confirm, setConfirm] = useState<Share | null>(null);
    const [revokeError, setRevokeError] = useState("");
    const [manualLink, setManualLink] = useState<{
        url: string;
        name: string;
    } | null>(null);
    const [editing, setEditing] = useState<Share | null>(null);
    const [locatingId, setLocatingId] = useState<string>();
    const locateRequest = useRef<AbortController | null>(null);
    useEffect(() => () => locateRequest.current?.abort(), []);
    // Expiry changes while this page is open, without a database refresh.
    const [, tick] = useState(0);
    useEffect(() => {
        const timer = setInterval(() => tick((n) => n + 1), 30000);
        return () => clearInterval(timer);
    }, []);
    useEffect(() => {
        const controller = new AbortController();
        const requestId = ++generation.current;
        setLoading(true);
        void api
            .shares(controller.signal)
            .then((result) => {
                if (
                    !controller.signal.aborted &&
                    requestId === generation.current
                ) {
                    setShares(result.shares);
                    setError("");
                }
            })
            .catch((cause) => {
                if (
                    !controller.signal.aborted &&
                    requestId === generation.current
                )
                    setError(errorMessage(cause));
            })
            .finally(() => {
                if (
                    !controller.signal.aborted &&
                    requestId === generation.current
                )
                    setLoading(false);
            });
        return () => controller.abort();
    }, [refresh]);
    const refreshShares = () =>
        run(async (signal) => {
            const requestId = ++generation.current;
            try {
                const result = await api.shares(signal);
                if (signal.aborted || requestId !== generation.current)
                    return false;
                setShares(result.shares);
                setError("");
                setLoading(false);
                return true;
            } catch (cause) {
                if (signal.aborted || requestId !== generation.current)
                    return false;
                setError(errorMessage(cause));
                throw cause;
            }
        }, "Shared links refreshed.");
    useEffect(() => {
        if (!copied) return;
        const timer = setTimeout(() => setCopied(""), 2500);
        return () => clearTimeout(timer);
    }, [copied]);
    const normalizedQuery = query.normalize("NFC").toLocaleLowerCase();
    const matchesQuery = (share: Share) =>
        ((share.name || "Shared Item") + " " + (share.label || ""))
            .normalize("NFC")
            .toLocaleLowerCase()
            .includes(normalizedQuery);
    const matches = shares.filter(matchesQuery);
    const ofKind = (wanted: LinkKind) =>
        matches.filter((share) => (share.kind ?? "share") === wanted);
    const matching = ofKind(kind);
    const active = matching.filter((share) => !shareExpired(share));
    const expired = matching.filter(shareExpired);
    const visible = (
        filter === "active" ? active : filter === "expired" ? expired : matching
    )
        .slice()
        .sort(
            (a, b) =>
                Number(shareExpired(a)) - Number(shareExpired(b)) ||
                Date.parse(b.created_at) - Date.parse(a.created_at),
        );
    const shown = visible.slice(0, limit);
    const alike = new Map<string, number>();
    for (const share of shown)
        alike.set(lookAlike(share), (alike.get(lookAlike(share)) ?? 0) + 1);
    const EmptyIcon = query ? Search : Link;
    const allFilter = useRef<HTMLButtonElement>(null);
    const showAllLinks = () => {
        setFilter("all");
        allFilter.current?.focus();
    };
    const revoke = async (share: Share) => {
        if (busy) return;
        if (!share.id) {
            onError("Refresh Shared Links before managing this entry.");
            return;
        }
        setBusy({ id: share.id, action: "revoke" });
        setRevokeError("");
        try {
            await api.revoke(share.path, share.id);
            generation.current++;
            setShares((current) =>
                current.filter((row) => row.id !== share.id),
            );
            setConfirm(null);
            onChange();
        } catch (cause) {
            if (confirm) setRevokeError(errorMessage(cause));
            else onError(errorMessage(cause));
        } finally {
            setBusy(null);
        }
    };
    const copy = async (share: Share, embed = false) => {
        if (busy) return;
        const issue = shareCopyIssue(share);
        if (issue) return;
        setBusy({ id: share.id!, action: embed ? "embed" : "copy" });
        setCopied("");
        const address = api.shareLink(share.path, share.id).then((result) => {
            if (share.kind === "download")
                return downloadUrl(result.auth, result.node_id);
            const link = shareUrl(
                result.auth,
                result.node_id,
                result.type === "folder",
            );
            return embed ? embedUrl(link) : link;
        });
        try {
            if (await copyText(address))
                setCopied((embed ? "embed:" : "") + share.id!);
            else
                setManualLink({
                    url: await address,
                    name: embed
                        ? "Embed Link"
                        : kindName(share.kind ?? "share"),
                });
        } catch (cause) {
            onError(errorMessage(cause));
        } finally {
            setBusy(null);
        }
    };
    const locate = async (share: Share) => {
        if (locateRequest.current) return;
        if (!share.id) {
            onError("Refresh Shared Links before managing this entry.");
            return;
        }
        const controller = new AbortController();
        locateRequest.current = controller;
        setLocatingId(share.id);
        try {
            const latest = await currentShareLocation(share, controller.signal);
            if (controller.signal.aborted) return;
            if (!latest)
                throw new Error(
                    "This shared item is no longer available. Refresh the list.",
                );
            onLocate(latest);
        } catch (cause) {
            if (!controller.signal.aborted) onError(errorMessage(cause));
        } finally {
            locateRequest.current = null;
            if (!controller.signal.aborted) setLocatingId(undefined);
        }
    };
    const copiedShare = shares.find(
        (share) => share.id === copied || "embed:" + share.id === copied,
    );
    return (
        <Tabs
            className="shares-page"
            data-kind={kind}
            data-embeds={shown.some((share) => share.type === "folder")}
            value={kind}
            onValueChange={(value) => {
                if (value) setKind(value as LinkKind);
            }}
            aria-busy={loading || refreshing}
        >
            <div className="shares-toolbar">
                <TabsList className="shares-kinds" aria-label="Link kinds">
                    {KINDS.map((entry) => (
                        <TabsTab key={entry.kind} value={entry.kind}>
                            {entry.name}s{" "}
                            <span>{ofKind(entry.kind).length}</span>
                        </TabsTab>
                    ))}
                </TabsList>
                <div
                    className="shares-filters"
                    ref={filterControls}
                    role="group"
                    aria-label="Filter Shared Links"
                >
                    {FILTERS.map(({ value, name }) => (
                        <button
                            key={value}
                            ref={value === "all" ? allFilter : undefined}
                            className="text-button"
                            aria-pressed={filter === value}
                            onClick={() => setFilter(value)}
                        >
                            {name}
                            <span>
                                {value === "all"
                                    ? matching.length
                                    : value === "active"
                                      ? active.length
                                      : expired.length}
                            </span>
                        </button>
                    ))}
                </div>
                <button
                    className="icon-button"
                    aria-label="Refresh Shared Links"
                    title="Refresh"
                    disabled={loading || refreshing}
                    onClick={() => void refreshShares()}
                >
                    {refreshing ? <Spinner /> : <RefreshCw size={18} />}
                </button>
            </div>
            <TabsPanel value={kind}>
                {error && (
                    <div className="page-load-error">
                        <ErrorNotice message={error} />
                        <button
                            className="secondary-button"
                            disabled={refreshing}
                            onClick={() => void refreshShares()}
                        >
                            {refreshing && <Spinner />} Try Again
                        </button>
                    </div>
                )}
                {loading && !shares.length ? (
                    <div
                        className="share-skeleton-list"
                        role="status"
                        aria-label="Loading shared links"
                    >
                        <span className="sr-only">Loading shared links…</span>
                        {Array.from({ length: 4 }, (_, i) => (
                            <div
                                key={i}
                                className="share-skeleton-row"
                                aria-hidden="true"
                            >
                                <span className="share-skeleton-icon skeleton-block" />
                                <div className="share-skeleton-details">
                                    <span
                                        className="skeleton-line"
                                        style={{
                                            width: `${55 - (i % 3) * 10}%`,
                                        }}
                                    />
                                    <span className="skeleton-line short" />
                                </div>
                                <span className="share-skeleton-badge skeleton-block" />
                            </div>
                        ))}
                    </div>
                ) : error && !shares.length ? null : !visible.length ? (
                    <div className="empty-state">
                        <EmptyIcon aria-hidden="true" />
                        <h2>
                            {query && !matching.length
                                ? `No Matching ${kindName(kind)}s`
                                : filter === "expired"
                                  ? "No Expired Links"
                                  : filter === "all"
                                    ? `No ${kindName(kind)}s`
                                    : `No Active ${kindName(kind)}s`}
                        </h2>
                        <p>
                            {matching.length
                                ? filter === "expired"
                                    ? "The links found are still active."
                                    : "The links found have expired."
                                : query
                                  ? "Try another name or clear the search."
                                  : filter === "expired"
                                    ? "Links that reach their expiry date will appear here."
                                    : kind === "download"
                                      ? "In My Files, open a file’s ⋯ menu and choose Copy Download Link."
                                      : "In My Files, open the ⋯ menu of a file or folder and choose Share Link."}
                        </p>
                        {matching.length || query || filter !== "expired" ? (
                            <button
                                className="secondary-button"
                                type="button"
                                onClick={
                                    matching.length
                                        ? showAllLinks
                                        : query
                                          ? onClearSearch
                                          : onBrowseFiles
                                }
                            >
                                {matching.length
                                    ? "Show all links"
                                    : query
                                      ? "Reset search"
                                      : "Open My Files"}
                            </button>
                        ) : null}
                    </div>
                ) : (
                    <>
                        <div className="share-columns" aria-hidden="true">
                            <span>Shared item</span>
                            <span>Expires</span>
                            <span>Created</span>
                            {kind === "share" && <span>Opens</span>}
                            <span>Actions</span>
                        </div>
                        <ul
                            ref={list}
                            className="shares-rows"
                            aria-label={kindName(kind) + "s"}
                        >
                            {shown.map((share, index) => (
                                <ShareRow
                                    key={
                                        share.id ||
                                        `${share.path}:${share.created_at}`
                                    }
                                    share={share}
                                    expiryTooltipId={`share-expiry-${index}`}
                                    showTime={alike.get(lookAlike(share))! > 1}
                                    busy={!!busy}
                                    action={
                                        share.id && busy?.id === share.id
                                            ? busy.action
                                            : undefined
                                    }
                                    copied={
                                        !share.id
                                            ? undefined
                                            : copied === share.id
                                              ? "copy"
                                              : copied === "embed:" + share.id
                                                ? "embed"
                                                : undefined
                                    }
                                    locating={
                                        locatingId !== undefined &&
                                        locatingId === share.id
                                    }
                                    locateBusy={!!locatingId}
                                    onCopy={(embed) => void copy(share, embed)}
                                    onEdit={() => setEditing(share)}
                                    onLocate={() => void locate(share)}
                                    onRemove={() => {
                                        setRevokeError("");
                                        setConfirm(share);
                                    }}
                                />
                            ))}
                        </ul>
                        {visible.length > limit && (
                            <div className="pagination">
                                <span>
                                    Showing {limit} of {visible.length}
                                </span>
                                <button
                                    type="button"
                                    className="secondary-button"
                                    onClick={() => {
                                        const next = limit + SHARES_PAGE;
                                        setLimit(next);
                                        // The button goes away with the last rows.
                                        if (next >= visible.length)
                                            requestAnimationFrame(() =>
                                                list.current
                                                    ?.querySelectorAll<HTMLElement>(
                                                        ".share-name",
                                                    )
                                                    [limit]?.focus(),
                                            );
                                    }}
                                >
                                    Show more links
                                </button>
                            </div>
                        )}
                    </>
                )}
                <span className="sr-only" role="status">
                    {busy?.action === "copy" || busy?.action === "embed"
                        ? "Copying " +
                          (busy.action === "embed"
                              ? "Embed Link"
                              : kindName(kind))
                        : copiedShare
                          ? (copied.startsWith("embed:")
                                ? "Embed Link"
                                : kindName(copiedShare.kind ?? "share")) +
                            " copied. " +
                            shareDescription(copiedShare)
                          : ""}
                </span>
                {confirm && (
                    <Modal
                        getFallbackFocus={getActiveFilter}
                        title={
                            shareExpired(confirm)
                                ? "Remove Expired Link?"
                                : "Revoke This Link?"
                        }
                        onClose={() => {
                            if (!busy) setConfirm(null);
                        }}
                    >
                        <ShareIdentity share={confirm} />
                        <p>
                            {shareExpired(confirm)
                                ? "Remove this expired entry from Shared Links."
                                : "People with this link will lose access."}{" "}
                            Other links are unaffected.
                        </p>
                        <ErrorNotice message={revokeError} />
                        <div className="dialog-actions">
                            <button
                                className="secondary-button"
                                disabled={!!busy}
                                onClick={() => setConfirm(null)}
                            >
                                Cancel
                            </button>
                            <button
                                className="danger-button"
                                disabled={!!busy}
                                onClick={() => void revoke(confirm)}
                            >
                                {busy ? (
                                    <Spinner />
                                ) : (
                                    <Link2Off size={16} aria-hidden="true" />
                                )}
                                {shareExpired(confirm)
                                    ? "Remove Entry"
                                    : "Revoke Link"}
                            </button>
                        </div>
                    </Modal>
                )}
                {editing && (
                    <EditShare
                        key={timezone}
                        share={editing}
                        getFallbackFocus={getActiveFilter}
                        onClose={() => setEditing(null)}
                        onSaved={(changes) => {
                            const updated = {
                                ...editing,
                                label: changes.label ?? editing.label,
                                expires_at:
                                    changes.expires_at === undefined
                                        ? editing.expires_at
                                        : changes.expires_at,
                            };
                            generation.current++;
                            setShares((current) =>
                                current.map((row) =>
                                    row.id === updated.id
                                        ? {
                                              ...row,
                                              label: updated.label,
                                              expires_at: updated.expires_at,
                                          }
                                        : row,
                                ),
                            );
                            setEditing(null);
                            onChange();
                        }}
                    />
                )}
                {manualLink && (
                    <Modal
                        title={"Copy " + manualLink.name}
                        onClose={() => setManualLink(null)}
                    >
                        <p>Select and copy the link below.</p>
                        <label htmlFor="existing-share-url">
                            {manualLink.name}
                        </label>
                        <input
                            id="existing-share-url"
                            readOnly
                            value={manualLink.url}
                            onFocus={(event) => event.target.select()}
                        />
                        <div className="dialog-actions">
                            <button
                                className="primary-button"
                                onClick={() => setManualLink(null)}
                            >
                                Done
                            </button>
                        </div>
                    </Modal>
                )}
            </TabsPanel>
        </Tabs>
    );
}

function ShareIdentity({ share }: { share: Share }) {
    return (
        <div className="share-dialog-identity">
            <strong>{share.name || "Shared Item"}</strong>
            {share.label && <span>{share.label}</span>}
            <span>{expiryDescription(share)}</span>
            <span>Created {formatTimestamp(share.created_at)}</span>
            {share.kind !== "download" && (
                <span>
                    {(share.open_count ?? 0).toLocaleString() +
                        opensUnit(share) +
                        (share.opens_since
                            ? " since " + formatDate(share.opens_since)
                            : "")}
                </span>
            )}
        </div>
    );
}

function ShareRow({
    share,
    expiryTooltipId,
    showTime,
    busy,
    action,
    copied,
    locating,
    locateBusy,
    onCopy,
    onEdit,
    onLocate,
    onRemove,
}: {
    share: Share;
    expiryTooltipId: string;
    /** Another link looks the same, so the date alone does not tell. */
    showTime: boolean;
    busy: boolean;
    action?: "copy" | "embed" | "revoke";
    copied?: "copy" | "embed";
    locating: boolean;
    locateBusy: boolean;
    onCopy: (embed: boolean) => void;
    onEdit: () => void;
    onLocate: () => void;
    onRemove: () => void;
}) {
    const ended = shareExpired(share);
    const name = share.name || "Shared Item";
    const folder = share.type === "folder";
    const location = share.folder_label || "My Files";
    const detailsId = share.id ? `share-details-${share.id}` : undefined;
    const expiry = expiryNotice(share);
    const expiryTime = shareExpiryTime(share);
    const created = new Date(share.created_at);
    const copyProps = { share, detailsId, busy, onCopy };
    return (
        <li
            className="share-row"
            data-share-id={share.id}
            data-status={ended ? "expired" : "active"}
            onDoubleClick={(event) => {
                if (!(event.target as HTMLElement).closest("button,a"))
                    onLocate();
            }}
        >
            <FileIcon name={name} folder={folder} />
            <div className="share-item">
                <div className="share-title">
                    <button
                        className="share-name"
                        title={name}
                        aria-describedby={detailsId}
                        aria-busy={locating}
                        aria-disabled={locateBusy}
                        onClick={onLocate}
                    >
                        {name}
                    </button>
                    {share.password_required && (
                        <span
                            className="share-protection"
                            title="Password protected"
                        >
                            <LockKeyhole size={14} aria-hidden="true" />
                            <span className="sr-only">Password protected</span>
                        </span>
                    )}
                    {share.label && (
                        <span className="share-link-label" title={share.label}>
                            {share.label}
                        </span>
                    )}
                </div>
                <span className="share-location" title={location}>
                    {location}
                </span>
                <span className="sr-only" id={detailsId}>
                    {shareDescription(share)}
                </span>
            </div>
            <div className="share-facts">
                <div className="share-expiry" data-state={expiry.state}>
                    {share.expires_at ? (
                        <time
                            dateTime={
                                Number.isFinite(expiryTime)
                                    ? new Date(expiryTime).toISOString()
                                    : undefined
                            }
                            tabIndex={0}
                            aria-describedby={expiryTooltipId}
                        >
                            {expiry.state === "later" ? (
                                <span className="share-fact-name">
                                    Expires{" "}
                                </span>
                            ) : (
                                <Clock size={13} aria-hidden="true" />
                            )}
                            {expiry.text}
                            <span
                                className="share-expiry-tooltip"
                                id={expiryTooltipId}
                                role="tooltip"
                                aria-hidden="true"
                            >
                                {formatTimestamp(share.expires_at)}
                            </span>
                        </time>
                    ) : (
                        expiry.text
                    )}
                </div>
                <time
                    className="share-created"
                    dateTime={share.created_at}
                    title={"Created " + formatTimestamp(share.created_at)}
                >
                    <span className="share-fact-name">Created </span>
                    {formatDate(share.created_at)}
                    {showTime && Number.isFinite(created.getTime()) && (
                        <span className="share-created-time">
                            {dateFormat("time", { timeStyle: "short" }).format(
                                created,
                            )}
                        </span>
                    )}
                </time>
                {share.kind !== "download" && (
                    <div
                        className="share-opens"
                        data-none={!share.open_count}
                        title={opensDescription(share)}
                    >
                        {(share.open_count ?? 0).toLocaleString()}
                        <span className="share-fact-name">
                            {opensUnit(share)}
                        </span>
                    </div>
                )}
            </div>
            <div className="share-row-actions">
                <CopyControl
                    {...copyProps}
                    copying={action === "copy"}
                    copied={copied === "copy"}
                />
                {share.id && (
                    <button
                        className="icon-button share-edit"
                        disabled={busy}
                        title="Edit link"
                        aria-label={
                            "Edit link " + (share.label || "for " + name)
                        }
                        aria-describedby={detailsId}
                        onClick={onEdit}
                    >
                        <Pencil size={18} aria-hidden="true" />
                    </button>
                )}
                <button
                    className="icon-button share-locate"
                    title="Show in Folder"
                    aria-label={"Show " + name + " in folder"}
                    aria-describedby={detailsId}
                    aria-busy={locating}
                    aria-disabled={locateBusy}
                    onClick={onLocate}
                >
                    {locating ? (
                        <Spinner />
                    ) : (
                        <FolderOpen size={18} aria-hidden="true" />
                    )}
                </button>
                {folder && (
                    <CopyControl
                        {...copyProps}
                        embed
                        copying={action === "embed"}
                        copied={copied === "embed"}
                    />
                )}
                <button
                    className="icon-button share-remove"
                    disabled={busy || !share.id}
                    aria-busy={action === "revoke"}
                    title={ended ? "Remove expired link" : "Revoke link"}
                    aria-label={
                        (ended
                            ? "Remove Expired Link for "
                            : "Revoke Link for ") + name
                    }
                    aria-describedby={detailsId}
                    onClick={onRemove}
                >
                    {action === "revoke" ? (
                        <Spinner />
                    ) : (
                        <Link2Off size={18} aria-hidden="true" />
                    )}
                </button>
            </div>
        </li>
    );
}

function CopyControl({
    share,
    embed = false,
    detailsId,
    busy,
    copying,
    copied,
    onCopy,
}: {
    share: Share;
    embed?: boolean;
    detailsId?: string;
    busy: boolean;
    copying: boolean;
    copied: boolean;
    onCopy: (embed: boolean) => void;
}) {
    const issue = shareCopyIssue(share);
    const target = share.label || share.name || "Shared Item";
    const linkName = embed ? "embed link" : "link";
    const title = copying
        ? "Copying " + linkName
        : copied
          ? (embed ? "Embed link" : "Link") + " copied"
          : "Copy " + linkName;
    const Icon = copied ? Check : embed ? Code : Copy;
    const control = (
        <span
            className={embed ? "share-embed-control" : "share-copy-control"}
            data-unavailable={!!issue}
            role={issue ? "group" : undefined}
            tabIndex={issue ? 0 : undefined}
            aria-label={
                issue ? `Copy ${linkName} unavailable for ${target}` : undefined
            }
            aria-description={issue || undefined}
            onClick={issue ? (event) => event.currentTarget.focus() : undefined}
        >
            <button
                className={
                    embed ? "icon-button share-embed-copy" : "share-copy"
                }
                data-copied={copied}
                disabled={busy || !!issue}
                aria-disabled={!!issue}
                aria-busy={copying}
                aria-label={`${title} for ${target}${issue ? ". " + issue : ""}`}
                aria-describedby={detailsId}
                title={issue ? undefined : title}
                onClick={() => onCopy(embed)}
            >
                {copying ? (
                    <Spinner />
                ) : (
                    <Icon size={embed ? 18 : 16} aria-hidden="true" />
                )}
                {!embed && (copied ? "Copied" : "Copy")}
            </button>
        </span>
    );
    return issue ? (
        <Tooltip
            label={issue}
            className="share-copy-explanation"
            floatingStrategy="fixed"
            events={{ focus: true, hover: true, touch: true }}
            multiline
            w={230}
        >
            {control}
        </Tooltip>
    ) : (
        control
    );
}

function EditShare({
    share,
    getFallbackFocus,
    onClose,
    onSaved,
}: {
    share: Share;
    getFallbackFocus: () => HTMLElement | null;
    onClose: () => void;
    onSaved: (changes: { label?: string; expires_at?: string | null }) => void;
}) {
    const [label, setLabel] = useState(share.label || "");
    const localDate = formatDateTimeInput(share.expires_at);
    const [expiry, setExpiry] = useState(localDate);
    const [never, setNever] = useState(!share.expires_at);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState("");
    const [password, setPassword] = useState("");
    const [removePassword, setRemovePassword] = useState(false);
    const { timezone, ready: timezoneReady } = useTimezone();
    const save = async () => {
        if (busy) return;
        setBusy(true);
        setError("");
        try {
            const changes: {
                share_id: string;
                label?: string;
                expires_at?: string | null;
                password?: string | null;
            } = { share_id: share.id! };
            if (label !== (share.label || "")) changes.label = label;
            if (never !== !share.expires_at || (!never && expiry !== localDate))
                changes.expires_at = never ? null : dateTimeInputToISO(expiry);
            if (removePassword) changes.password = null;
            else if (password) changes.password = password;
            await request("/api/v1/shares", changes, { method: "PATCH" });
            onSaved(changes);
        } catch (cause) {
            setError(errorMessage(cause));
        } finally {
            setBusy(false);
        }
    };
    return (
        <Modal
            title={
                share.kind === "download"
                    ? "Edit download link"
                    : "Edit share link"
            }
            getFallbackFocus={getFallbackFocus}
            onClose={() => {
                if (!busy) onClose();
            }}
        >
            <form
                onSubmit={(event) => {
                    event.preventDefault();
                    void save();
                }}
            >
                <ShareIdentity share={share} />
                <label htmlFor="edit-share-label">Link label</label>
                <input
                    id="edit-share-label"
                    maxLength={80}
                    value={label}
                    onChange={(event) => setLabel(event.target.value)}
                />
                <label className="share-toggle">
                    <input
                        type="checkbox"
                        checked={never}
                        onChange={(event) => setNever(event.target.checked)}
                    />
                    No expiry
                </label>
                {!never && (
                    <>
                        <label htmlFor="edit-share-expiry">
                            Expiry date and time ({timezone})
                        </label>
                        <input
                            id="edit-share-expiry"
                            type="datetime-local"
                            required
                            value={expiry}
                            disabled={!timezoneReady}
                            aria-describedby={
                                timezoneReady
                                    ? undefined
                                    : "edit-share-expiry-wait"
                            }
                            onChange={(event) => setExpiry(event.target.value)}
                        />
                        {!timezoneReady && (
                            <p id="edit-share-expiry-wait" className="muted">
                                Waiting for the drive’s timezone…
                            </p>
                        )}
                    </>
                )}
                {share.kind !== "download" && (
                    <PasswordInput
                        label={
                            share.password_required
                                ? "New share password (optional)"
                                : "Share password (optional)"
                        }
                        value={password}
                        maxLength={255}
                        disabled={busy || removePassword}
                        autoComplete="new-password"
                        onChange={(event) =>
                            setPassword(event.currentTarget.value)
                        }
                    />
                )}
                {share.password_required && (
                    <label className="share-toggle">
                        <input
                            type="checkbox"
                            checked={removePassword}
                            disabled={busy}
                            onChange={(event) => {
                                setRemovePassword(event.target.checked);
                                if (event.target.checked) setPassword("");
                            }}
                        />
                        Remove password requirement
                    </label>
                )}
                <ErrorNotice message={error} />
                <div className="dialog-actions">
                    <button
                        className="secondary-button"
                        type="button"
                        disabled={busy}
                        onClick={onClose}
                    >
                        Cancel
                    </button>
                    <button className="primary-button" disabled={busy}>
                        {busy && <Spinner />}Save changes
                    </button>
                </div>
            </form>
        </Modal>
    );
}

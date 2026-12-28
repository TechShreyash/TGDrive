import {
    resourceBytes as formatBytes,
    type HelperMemory,
    type PerformanceSnapshot,
} from "./performanceApi";

type Tuning = NonNullable<PerformanceSnapshot["tuning"]>;

const LIMITS: Record<string, string> = {
    cpu: "CPU",
    memory: "Free memory",
    helpers: "Memory for helper programs",
    stream_memory: "Memory for streams",
    telegram: "Telegram",
    transfers: "Concurrent transfers",
    speed_limit: "Your speed limit",
};

export function currentLimit(codes: string[]): string {
    return (
        codes.map((code) => LIMITS[code] ?? code).join(", ") || "Nothing waits"
    );
}

export function helperStatus(helper: HelperMemory): string {
    const running = helper.running + " running";
    if (!helper.waiting) return running;
    return (
        running +
        ", " +
        helper.waiting +
        (helper.waiting_for === "memory"
            ? " waiting for free memory"
            : " waiting for their turn")
    );
}

/** What TGDrive measured, the sizes it chose, and what holds work back now. */
export default function ServerSize({ tuning }: { tuning: Tuning }) {
    const { server, sizes, helpers, torrents, limited_by: limitedBy } = tuning;
    if (!server || !sizes) return null;
    const facts = [
        {
            label: "CPU",
            value: server.cores
                ? server.cores.toLocaleString() +
                  (server.cores === 1 ? " core" : " cores")
                : "Not measured",
            detail: sizes.io_threads + " worker threads",
        },
        {
            label: "Memory",
            value: server.memory_bytes
                ? formatBytes(server.memory_bytes)
                : "Not measured",
            detail: server.memory_shared
                ? "Shared with other programs on this server"
                : "Limit for TGDrive",
        },
        {
            label: "Work at the same time",
            value: sizes.transfers + " transfers",
            detail:
                sizes.previews +
                (sizes.previews === 1 ? " preview" : " previews") +
                ", " +
                sizes.archive_jobs +
                (sizes.archive_jobs === 1 ? " archive job" : " archive jobs"),
        },
        ...(helpers
            ? [
                  {
                      label: "Previews and archives",
                      value: formatBytes(helpers.budget_bytes),
                      detail: helperStatus(helpers),
                  },
              ]
            : []),
        ...(torrents
            ? [
                  {
                      label: "Torrents",
                      value: formatBytes(torrents.budget_bytes),
                      detail: helperStatus(torrents),
                  },
              ]
            : []),
        ...(limitedBy
            ? [
                  {
                      label: "Limited by",
                      value: currentLimit(limitedBy),
                      detail: "What work is waiting for now",
                  },
              ]
            : []),
    ];
    return (
        <div className="tuning-group">
            <div className="tuning-group-header">
                <h4>This server</h4>
            </div>
            <dl className="tuning-facts">
                {facts.map(({ label, value, detail }) => (
                    <div key={label} className="tuning-fact-item">
                        <dt>{label}</dt>
                        <dd>{value}</dd>
                        <dd className="tuning-fact-detail">{detail}</dd>
                    </div>
                ))}
            </dl>
        </div>
    );
}

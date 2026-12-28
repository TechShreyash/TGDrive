import { Button, Checkbox } from "@mantine/core";
import { TabsPanel } from "@ui-sdk/react/tabs";
import {
    ArrowDown,
    ArrowUp,
    ChevronRight,
    CircleAlert,
    CircleCheck,
    CircleMinus,
    Database,
    Download,
    Gauge,
    Globe,
    Lightbulb,
    RotateCcw,
    Send,
    Server,
    TriangleAlert,
    X,
    type LucideIcon,
} from "lucide-react";
import {
    useCallback,
    useEffect,
    useRef,
    useState,
    type ReactNode,
} from "react";
import { errorMessage } from "../../shared/api";
import { ErrorNotice } from "../../shared/components";
import SettingHelp from "../../shared/SettingHelp";
import { usePolledResource } from "../../shared/usePolledResource";
import { Card, Facts } from "./kit/Kit";
import "./SpeedCheck.css";
import {
    measureBrowser,
    speedCheckApi,
    type BrowserReadings,
    type SpeedCheckState,
    type SpeedReport,
    type SpeedStage,
    type SpeedVerdict,
} from "./speedCheckApi";

const VERDICTS: Record<SpeedVerdict, { word: string; Icon: LucideIcon }> = {
    good: { word: "Good", Icon: CircleCheck },
    slow: { word: "Slow", Icon: TriangleAlert },
    problem: { word: "Problem", Icon: CircleAlert },
    skipped: { word: "Not measured", Icon: CircleMinus },
};

const GROUPS: {
    title: string;
    about: string;
    icon: LucideIcon;
    parts: string[];
}[] = [
    {
        title: "Your connection",
        about: "Between this browser and the server",
        icon: Globe,
        parts: ["browser_"],
    },
    {
        title: "Telegram",
        about: "Between the server and Telegram",
        icon: Send,
        parts: ["telegram_"],
    },
    {
        title: "Server",
        about: "Processor, memory and disk",
        icon: Server,
        parts: ["processor", "memory", "disk_", "cache_", "reaction"],
    },
    {
        title: "Database and pages",
        about: "MongoDB, folders and search",
        icon: Database,
        parts: ["database_", "page_"],
    },
];

/** Parts in the order of the groups. An unknown part joins the server. */
export function groupStages(stages: SpeedStage[]) {
    const groupOf = (stage: SpeedStage) =>
        GROUPS.find(({ parts }) =>
            parts.some((part) => stage.id.startsWith(part)),
        )?.title ?? "Server";
    return GROUPS.map((group) => ({
        ...group,
        stages: stages.filter((stage) => groupOf(stage) === group.title),
    })).filter(({ stages: found }) => found.length);
}

/** How much of the good value a part reached: 1 is fast enough. */
export function reachedShare({ value, target }: SpeedStage): number | null {
    const good = Number.parseFloat(target.replaceAll(",", ""));
    if (typeof value !== "number" || !(good > 0)) return null;
    if (target.endsWith("or more")) return Math.min(1, value / good);
    return value > 0 ? Math.min(1, good / value) : 1;
}

/** The speeds of one account and of all, as bars that can be compared. */
function Speeds({ stage, fastest }: { stage: SpeedStage; fastest: number }) {
    return (
        <dl className="pf-speeds">
            {stage.speeds?.map(({ label, value, result }) => (
                <div key={label}>
                    <dt>{label}</dt>
                    <dd>{result}</dd>
                    <dd className="pf-speeds-bar" aria-hidden="true">
                        <span
                            style={{
                                width:
                                    Math.max(1, (value / fastest) * 100) + "%",
                            }}
                        />
                    </dd>
                </div>
            ))}
        </dl>
    );
}

function Accounts({ stage }: { stage: SpeedStage }) {
    return (
        <details className="pf-each-account">
            <summary>
                <ChevronRight size={15} aria-hidden="true" />
                Each account
                <span className="sr-only">: {stage.label}</span>
            </summary>
            <ul>
                {stage.accounts?.map(({ label, result, problem }) => (
                    <li key={label}>
                        <span>{label}</span>
                        <strong>{result}</strong>
                        {problem && <small>{problem}</small>}
                    </li>
                ))}
            </ul>
        </details>
    );
}

function Part({ stage, fastest }: { stage: SpeedStage; fastest: number }) {
    const { word, Icon } = VERDICTS[stage.verdict];
    // A single speed is already the result.
    const compared = (stage.speeds?.length ?? 0) > 1;
    const share = compared ? null : reachedShare(stage);
    const { previous } = stage;
    const Arrow = previous?.better ? ArrowUp : ArrowDown;
    const change = previous && (
        <small className="pf-change" data-better={previous.better || undefined}>
            <Arrow size={13} aria-hidden="true" />
            <span className="sr-only">
                {previous.better ? "Better: " : "Worse: "}
            </span>
            was {previous.result}
        </small>
    );
    return (
        <li data-verdict={stage.verdict}>
            <span className="pf-verdict" title={word}>
                <Icon size={17} aria-hidden="true" />
                <span className="sr-only">{word}: </span>
            </span>
            <span>{stage.label}</span>
            <strong>{stage.result}</strong>
            {share !== null && (
                <span className="pf-reached" aria-hidden="true">
                    <span style={{ width: Math.max(2, share * 100) + "%" }} />
                </span>
            )}
            {compared && change}
            {stage.verdict !== "skipped" && (
                <small>{"Good: " + stage.target}</small>
            )}
            {!compared && change}
            {compared && <Speeds stage={stage} fastest={fastest} />}
            {(stage.verdict === "skipped" ||
                stage.id.startsWith("telegram_")) &&
                stage.detail && <p className="pf-note">{stage.detail}</p>}
            {/* With one account, its speed is already there. */}
            {(stage.accounts?.length ?? 0) > 1 && <Accounts stage={stage} />}
        </li>
    );
}

const agoFormat = new Intl.RelativeTimeFormat("en");

export function measuredAgo(milliseconds: number): string {
    const minutes = Math.floor(milliseconds / 60_000);
    if (minutes < 1) return "Server measured just now";
    const ago =
        minutes < 60
            ? agoFormat.format(-minutes, "minute")
            : minutes < 48 * 60
              ? agoFormat.format(-Math.floor(minutes / 60), "hour")
              : agoFormat.format(-Math.floor(minutes / 60 / 24), "day");
    return "Server measured " + ago;
}

/** The age of a result that visitors share, kept right while it is open. */
function MeasuredAgo({ at }: { at: number }) {
    const [now, setNow] = useState(Date.now);
    useEffect(() => {
        const timer = setInterval(() => setNow(Date.now()), 15_000);
        return () => clearInterval(timer);
    }, []);
    return measuredAgo(now - at);
}

export function SpeedCheckReport({
    report,
    measuredAt = null,
    own,
    children,
}: {
    report: SpeedReport;
    /** Set for a visitor, who can get a result that somebody else started. */
    measuredAt?: number | null;
    /** The connection of this visitor, which only this page and its files have. */
    own?: BrowserReadings;
    /** The button that starts another check. */
    children?: ReactNode;
}) {
    // The server sorts the parts, the slowest first.
    const fixes = report.stages.filter(
        ({ verdict }) => verdict === "slow" || verdict === "problem",
    );
    const worst: SpeedVerdict = fixes.some(
        ({ verdict }) => verdict === "problem",
    )
        ? "problem"
        : fixes.length
          ? "slow"
          : "good";
    const { Icon } = VERDICTS[worst];
    // Both ways to Telegram share one scale.
    const fastest = Math.max(
        1,
        ...report.stages.flatMap(({ speeds = [] }) =>
            speeds.map(({ value }) => value),
        ),
    );
    return (
        <div className="pf-stack">
            <div className="pf-card pf-speed-result" data-verdict={worst}>
                <span className="pf-speed-icon">
                    <Icon size={24} aria-hidden="true" />
                </span>
                <div>
                    {/* The next sentence repeats what the list below explains. */}
                    <h3>
                        {report.summary
                            .split(/\. (?=[A-Z])/)[0]!
                            .replace(/\.$/, "")}
                    </h3>
                    <p className="pf-note">
                        {measuredAt === null ? (
                            report.finished_at
                        ) : (
                            <MeasuredAgo at={measuredAt} />
                        )}
                    </p>
                </div>
                {children}
            </div>
            {report.answers && report.answers.length > 0 && (
                <Card title="What this means for you" icon={Lightbulb}>
                    <Facts
                        facts={report.answers.map(
                            ({ label, result, reason }) => ({
                                label,
                                value:
                                    result.charAt(0).toUpperCase() +
                                    result.slice(1),
                                detail: reason,
                            }),
                        )}
                    />
                </Card>
            )}
            {fixes.length > 0 && (
                <Card title="What to improve" icon={Gauge}>
                    <ol className="pf-fixes" aria-label="What to improve">
                        {fixes.map((stage) => (
                            <li key={stage.id} data-verdict={stage.verdict}>
                                <span className="pf-verdict-pill">
                                    {VERDICTS[stage.verdict].word}
                                </span>
                                <div>
                                    <strong>{stage.label}</strong>
                                    <p className="pf-note">
                                        {stage.detail} {stage.advice}{" "}
                                        <a
                                            className="pf-link"
                                            href={stage.link}
                                            target="_blank"
                                            rel="noreferrer"
                                            aria-label={
                                                "How to improve: " + stage.label
                                            }
                                        >
                                            How to improve it
                                        </a>
                                    </p>
                                </div>
                                <div className="pf-fix-result">
                                    <strong>{stage.result}</strong>
                                    <span>{"Good: " + stage.target}</span>
                                </div>
                            </li>
                        ))}
                    </ol>
                </Card>
            )}
            <div
                className="pf-parts"
                role="group"
                aria-label="Speed check results"
            >
                {groupStages(report.stages).map(({ title, icon, stages }) => (
                    <Card key={title} title={title} icon={icon}>
                        <ul aria-label={title}>
                            {stages.map((stage) => (
                                <Part
                                    key={stage.id}
                                    stage={stage}
                                    fastest={fastest}
                                />
                            ))}
                        </ul>
                    </Card>
                ))}
            </div>
            <div className="pf-speed-foot">
                <p className="pf-note">
                    A full bar means fast enough. {report.notes.join(" ")}
                </p>
                {(
                    [
                        ["markdown", "Save as Markdown"],
                        ["json", "Save as JSON"],
                    ] as const
                ).map(([format, label]) => (
                    <a
                        key={format}
                        className="pf-link"
                        href={speedCheckApi.reportUrl(format, own)}
                        download
                    >
                        <Download size={15} aria-hidden="true" /> {label}
                    </a>
                ))}
            </div>
        </div>
    );
}

/**
 * The speed check of this server. Visitors of a public demo measure their own
 * connection each time and share one check of the server.
 */
export default function SpeedCheckTab({
    active,
    demoMode,
}: {
    active: boolean;
    demoMode: boolean;
}) {
    const [state, setState] = useState<SpeedCheckState | null>(null);
    const [measuredAt, setMeasuredAt] = useState<number | null>(null);
    const [own, setOwn] = useState<BrowserReadings>();
    const [telegram, setTelegram] = useState(true);
    // The browser part runs here before the server starts its own.
    const [preparing, setPreparing] = useState(false);
    const [stopping, setStopping] = useState(false);
    const [error, setError] = useState("");
    const [round, setRound] = useState(0);
    const browser = useRef<AbortController | null>(null);
    useEffect(() => () => browser.current?.abort(), []);

    const show = useCallback((value: SpeedCheckState) => {
        setState(value);
        setMeasuredAt(Date.now() - 1000 * (value.report_age_seconds ?? 0));
    }, []);
    const poll = useCallback(
        async (signal: AbortSignal) => {
            try {
                const value = await speedCheckApi.state(signal, own);
                if (signal.aborted) return null;
                show(value);
                setError("");
                // Nothing is asked again until somebody starts a check here.
                if (value.phase !== "running") return null;
                return demoMode ? 2000 : 1000;
            } catch (cause) {
                if (signal.aborted) return null;
                setError(errorMessage(cause));
                return 5000;
            }
        },
        [demoMode, own, show],
    );
    // The interval only lets a check go on when a hidden page is shown again.
    usePolledResource(poll, 1000, active, round);

    const start = async () => {
        const controller = new AbortController();
        browser.current = controller;
        setPreparing(true);
        setError("");
        try {
            const readings = await measureBrowser({
                signal: controller.signal,
                visitor: demoMode,
            });
            const value = await speedCheckApi.start(telegram, readings);
            if (!controller.signal.aborted) {
                show(value);
                if (demoMode) setOwn(readings);
            }
        } catch (cause) {
            if (!controller.signal.aborted) setError(errorMessage(cause));
        } finally {
            if (browser.current === controller) {
                browser.current = null;
                setPreparing(false);
                setRound((current) => current + 1);
            }
        }
    };
    const stop = async () => {
        if (browser.current) {
            browser.current.abort();
            browser.current = null;
            setPreparing(false);
            return;
        }
        setStopping(true);
        try {
            show(await speedCheckApi.cancel());
        } catch (cause) {
            setError(errorMessage(cause));
        } finally {
            setStopping(false);
            setRound((current) => current + 1);
        }
    };

    const running = state?.phase === "running";
    const busy = preparing || running;
    const step = preparing
        ? "Measuring the way between this browser and the server"
        : state?.step;
    const unfinished =
        state?.phase === "failed" || (demoMode && state?.phase === "cancelled");
    const problem = unfinished
        ? state.detail ||
          "The speed check did not finish." +
              (demoMode ? " Try again in a few minutes." : "")
        : "";
    const steps = (state?.steps || 1) + 1;
    const done = preparing ? 0 : (state?.steps_done ?? 0) + 1;
    const report = busy ? null : state?.report;
    const includeTelegram = !demoMode && (
        <div className="pf-speed-telegram">
            <Checkbox
                label="Include Telegram"
                checked={telegram}
                onChange={(event) => setTelegram(event.currentTarget.checked)}
            />
            <SettingHelp label="Include Telegram">
                <p>
                    Sends up to 24 MiB of random data to Telegram, reads it back
                    and deletes it. If Telegram asks an account to wait, the
                    check reports it.
                </p>
            </SettingHelp>
        </div>
    );
    return (
        <TabsPanel value="speed" keepMounted>
            <section className="pf-stack" aria-label="Speed check">
                {!report && (
                    <div className="pf-card pf-speed-hero">
                        <span className="pf-speed-icon">
                            <Gauge size={26} aria-hidden="true" />
                        </span>
                        <h3>Find what slows your TGDrive down</h3>
                        <p className="pf-note">
                            One check measures every part and shows which one to
                            improve. It takes up to two minutes, and you can
                            keep using TGDrive.
                        </p>
                        {busy ? (
                            <div className="pf-speed-progress">
                                <p role="status">{step}…</p>
                                <progress
                                    aria-label="Speed check progress"
                                    max={steps}
                                    value={done}
                                />
                                {!demoMode && (
                                    <Button
                                        type="button"
                                        variant="default"
                                        leftSection={
                                            <X size={16} aria-hidden="true" />
                                        }
                                        disabled={stopping}
                                        onClick={() => void stop()}
                                    >
                                        {stopping ? "Stopping…" : "Stop check"}
                                    </Button>
                                )}
                            </div>
                        ) : (
                            <>
                                <Button
                                    type="button"
                                    size="md"
                                    leftSection={
                                        <Gauge size={18} aria-hidden="true" />
                                    }
                                    disabled={!state}
                                    onClick={() => void start()}
                                >
                                    Start check
                                </Button>
                                {includeTelegram}
                            </>
                        )}
                        <ErrorNotice message={error || (busy ? "" : problem)} />
                        <ul className="pf-speed-parts">
                            {GROUPS.map(({ title, about, icon: Icon }) => (
                                <li key={title}>
                                    <Icon size={18} aria-hidden="true" />
                                    <strong>{title}</strong>
                                    <span>{about}</span>
                                </li>
                            ))}
                        </ul>
                    </div>
                )}
                {report && (
                    <>
                        <ErrorNotice message={error || problem} />
                        <SpeedCheckReport
                            report={report}
                            measuredAt={demoMode ? measuredAt : null}
                            own={own}
                        >
                            <div className="pf-speed-again">
                                {includeTelegram}
                                <Button
                                    type="button"
                                    variant="default"
                                    leftSection={
                                        <RotateCcw
                                            size={16}
                                            aria-hidden="true"
                                        />
                                    }
                                    onClick={() => void start()}
                                >
                                    Check again
                                </Button>
                            </div>
                        </SpeedCheckReport>
                    </>
                )}
            </section>
        </TabsPanel>
    );
}

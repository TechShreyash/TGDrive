import { Button, Checkbox } from "@mantine/core";
import {
    CircleAlert,
    CircleCheck,
    CircleMinus,
    Download,
    Gauge,
    TriangleAlert,
    X,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, errorMessage } from "../../shared/api";
import { ErrorNotice, Spinner } from "../../shared/components";
import { usePolledResource } from "../../shared/usePolledResource";
import "./SpeedCheck.css";
import {
    measureBrowser,
    speedCheckApi,
    type SpeedCheckState,
    type SpeedReport,
    type SpeedVerdict,
} from "./speedCheckApi";

const VERDICTS: Record<
    SpeedVerdict,
    { word: string; Icon: typeof CircleCheck }
> = {
    good: { word: "Good", Icon: CircleCheck },
    slow: { word: "Slow", Icon: TriangleAlert },
    problem: { word: "Problem", Icon: CircleAlert },
    skipped: { word: "Not measured", Icon: CircleMinus },
};

export function SpeedCheckReport({ report }: { report: SpeedReport }) {
    return (
        <div className="speed-check-report">
            <p className="speed-check-summary">{report.summary}</p>
            <p className="settings-help">
                {report.finished_at} · slowest part first
            </p>
            <ul className="speed-check-parts" aria-label="Speed check results">
                {report.stages.map((stage) => {
                    const { word, Icon } = VERDICTS[stage.verdict];
                    return (
                        <li key={stage.id} data-verdict={stage.verdict}>
                            <span className="speed-check-verdict">
                                <Icon size={16} aria-hidden="true" />
                                {word}
                            </span>
                            <span className="speed-check-part">
                                {stage.label}
                            </span>
                            <span className="speed-check-result">
                                <strong>{stage.result}</strong>
                                <span>Good: {stage.target}</span>
                            </span>
                            {(stage.detail || stage.advice) && (
                                <p className="speed-check-detail">
                                    {stage.detail} {stage.advice}{" "}
                                    {stage.advice && (
                                        <a
                                            className="inline-link"
                                            href={stage.link}
                                            target="_blank"
                                            rel="noreferrer"
                                            aria-label={
                                                "How to improve: " + stage.label
                                            }
                                        >
                                            How to improve it
                                        </a>
                                    )}
                                </p>
                            )}
                        </li>
                    );
                })}
            </ul>
            {report.notes.map((note) => (
                <p key={note} className="settings-help">
                    {note}
                </p>
            ))}
            <div className="speed-check-actions">
                {(
                    [
                        ["markdown", "Save as Markdown"],
                        ["json", "Save as JSON"],
                    ] as const
                ).map(([format, label]) => (
                    <a
                        key={format}
                        className="inline-link"
                        href={speedCheckApi.reportUrl(format)}
                        download
                    >
                        <Download size={16} aria-hidden="true" /> {label}
                    </a>
                ))}
            </div>
        </div>
    );
}

export default function SpeedCheck({ active }: { active: boolean }) {
    const [state, setState] = useState<SpeedCheckState | null>(null);
    const [telegram, setTelegram] = useState(true);
    // The browser part runs here before the server starts its own.
    const [preparing, setPreparing] = useState(false);
    const [stopping, setStopping] = useState(false);
    const [refused, setRefused] = useState(false);
    const [error, setError] = useState("");
    const [round, setRound] = useState(0);
    const browser = useRef<AbortController | null>(null);
    useEffect(() => () => browser.current?.abort(), []);

    const poll = useCallback(async (signal: AbortSignal) => {
        try {
            const value = await speedCheckApi.state(signal);
            if (signal.aborted) return null;
            setState(value);
            setError("");
            // Nothing is asked again until somebody starts a check here.
            return value.phase === "running" ? 1000 : null;
        } catch (cause) {
            if (signal.aborted) return null;
            if (cause instanceof ApiError && cause.status === 403) {
                setRefused(true);
                return null;
            }
            setError(errorMessage(cause));
            return 5000;
        }
    }, []);
    usePolledResource(poll, null, active && !refused, round);

    const start = async () => {
        const controller = new AbortController();
        browser.current = controller;
        setPreparing(true);
        setError("");
        try {
            const readings = await measureBrowser({
                signal: controller.signal,
            });
            const value = await speedCheckApi.start(telegram, readings);
            if (!controller.signal.aborted) setState(value);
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
            setState(await speedCheckApi.cancel());
        } catch (cause) {
            setError(errorMessage(cause));
        } finally {
            setStopping(false);
            setRound((current) => current + 1);
        }
    };

    if (refused) return null;
    const running = state?.phase === "running";
    const busy = preparing || running;
    const step = preparing
        ? "Measuring the way between this browser and the server"
        : state?.step;
    const problem =
        state?.phase === "failed"
            ? state.detail || "The speed check did not finish."
            : "";
    return (
        <section
            className="performance-section speed-check"
            aria-labelledby="speed-check-heading"
        >
            <div className="performance-section-title">
                <h3 id="speed-check-heading">Speed check</h3>
            </div>
            <p className="settings-help">
                Find the slowest part of your server. The check takes up to two
                minutes. You can use TGDrive meanwhile; transfers can be a
                little slower.
            </p>
            {busy ? (
                <div className="speed-check-progress">
                    <p role="status">
                        <Spinner /> {step}…
                    </p>
                    <progress
                        aria-label="Speed check progress"
                        max={(state?.steps || 1) + 1}
                        value={preparing ? 0 : (state?.steps_done ?? 0) + 1}
                    />
                    <Button
                        type="button"
                        variant="default"
                        disabled={stopping}
                        onClick={() => void stop()}
                    >
                        <X size={16} aria-hidden="true" />{" "}
                        {stopping ? "Stopping…" : "Stop check"}
                    </Button>
                </div>
            ) : (
                <div className="speed-check-start">
                    <Checkbox
                        label="Include Telegram"
                        description="Sends up to 24 MiB of random data to your storage channel and deletes it again. If Telegram asks an account to wait, the check reports it."
                        checked={telegram}
                        onChange={(event) =>
                            setTelegram(event.currentTarget.checked)
                        }
                    />
                    <Button
                        type="button"
                        variant={state?.report ? "default" : "filled"}
                        disabled={!state}
                        onClick={() => void start()}
                    >
                        <Gauge size={16} aria-hidden="true" />{" "}
                        {state?.report ? "Check again" : "Start check"}
                    </Button>
                </div>
            )}
            <ErrorNotice message={error || (busy ? "" : problem)} />
            {!busy && state?.report && (
                <SpeedCheckReport report={state.report} />
            )}
        </section>
    );
}

import { useLayoutEffect, useRef, useState, type SyntheticEvent } from "react";
import { Play, RotateCcw } from "lucide-react";
import {
    trackAudioProgress,
    type AudioProgress,
    type AudioResume,
} from "./audioProgress";
import type { ReaderProgressMode } from "./ReaderProgress";
import { formatVideoTime } from "./video/videoProgressHelpers";

/** The browser's audio player, which goes on where the listener stopped. */
export default function AudioPlayer({
    fileId,
    progressMode,
    src,
    onReceiving,
    onError,
}: {
    fileId: string;
    progressMode: ReaderProgressMode | null;
    src: string;
    onReceiving: (receiving: boolean) => void;
    onError: (event: SyntheticEvent<HTMLElement>) => void;
}) {
    const audio = useRef<HTMLAudioElement>(null);
    const progress = useRef<AudioProgress | null>(null);
    const [resume, setResume] = useState<AudioResume | null>(null);
    const [problem, setProblem] = useState("");
    // Before the element is removed: it then loses its position.
    useLayoutEffect(() => {
        setResume(null);
        setProblem("");
        const tracked = trackAudioProgress(audio.current!, {
            fileId,
            mode: progressMode,
            onResume: setResume,
            onProblem: setProblem,
        });
        progress.current = tracked;
        return () => {
            progress.current = null;
            tracked.dispose();
        };
    }, [fileId, progressMode]);
    useLayoutEffect(() => {
        const node = audio.current!;
        if (!node.hasAttribute("src")) node.setAttribute("src", src);
        return () => {
            // A removed element would go on playing and downloading.
            node.pause();
            node.removeAttribute("src");
            node.load();
        };
    }, [src]);
    // The pressed button goes away, so its player takes the focus.
    const answer = (act: (tracked: AudioProgress) => void) => () => {
        if (progress.current) act(progress.current);
        audio.current?.focus();
    };
    const startOver = (
        <button
            type="button"
            className="text-button"
            onClick={answer((tracked) => tracked.startOver())}
        >
            <RotateCcw size={16} aria-hidden="true" /> Start over
        </button>
    );
    return (
        <>
            <audio
                ref={audio}
                src={src}
                controls
                preload="metadata"
                onLoadedMetadata={() => onReceiving(false)}
                onWaiting={() => onReceiving(true)}
                onPlaying={() => onReceiving(false)}
                onError={onError}
            />
            <div className="audio-resume">
                {resume?.applied ? (
                    <>
                        <span role="status">
                            Resumed at {formatVideoTime(resume.time)}
                        </span>
                        {startOver}
                    </>
                ) : resume ? (
                    <>
                        <button
                            type="button"
                            className="text-button"
                            onClick={answer((tracked) =>
                                tracked.continueSaved(),
                            )}
                        >
                            <Play size={16} aria-hidden="true" /> Continue from{" "}
                            {formatVideoTime(resume.time)}
                        </button>
                        <button
                            type="button"
                            className="text-button"
                            onClick={answer((tracked) => tracked.keepPlaying())}
                        >
                            Keep playing from here
                        </button>
                    </>
                ) : problem ? (
                    <span role="status">{problem}</span>
                ) : null}
            </div>
        </>
    );
}

import { useEffect, useState, type ComponentType } from "react";
import { RefreshCw } from "lucide-react";
import { Spinner } from "../../shared/components";
import PreviewFeedback from "./PreviewFeedback";

/** Import a viewer's script, trying again once after a short wait. */
export async function importViewer<T>(
    load: () => Promise<T>,
    delayMs = 1000,
): Promise<T> {
    try {
        return await load();
    } catch {
        await new Promise((resolve) => setTimeout(resolve, delayMs));
        return load();
    }
}

/**
 * Some browsers remember a failed import, and an update of TGDrive removes the
 * old script. Then only a reload helps, but a reload also ends device uploads,
 * so it is offered after another try failed.
 */
export function ViewerUnavailable({
    offerReload,
    onRetry,
}: {
    offerReload: boolean;
    onRetry: () => void;
}) {
    return (
        <PreviewFeedback
            title="Viewer could not load"
            action={
                <button
                    type="button"
                    className="secondary-button"
                    onClick={
                        offerReload ? () => window.location.reload() : onRetry
                    }
                >
                    <RefreshCw size={16} />{" "}
                    {offerReload ? "Reload Viewer" : "Try Again"}
                </button>
            }
        >
            <p role="alert">
                {offerReload
                    ? "TGDrive may have been updated. Reload the page, or download the original. Reloading stops uploads that are still sending from this page."
                    : "Check your connection and try again, or download the original."}
            </p>
        </PreviewFeedback>
    );
}

/** A viewer whose script loads when the first file needs it. */
export function lazyViewer<Props extends object>(
    label: string,
    load: () => Promise<{ default: ComponentType<Props> }>,
) {
    let loaded: ComponentType<Props> | undefined;
    return function LazyViewer(props: Props) {
        const [Viewer, setViewer] = useState(() => loaded);
        const [attempt, setAttempt] = useState(0);
        const [failed, setFailed] = useState(false);
        useEffect(() => {
            if (Viewer) return;
            let current = true;
            importViewer(load).then(
                (module) => {
                    loaded = module.default;
                    if (current) setViewer(() => module.default);
                },
                () => {
                    if (current) setFailed(true);
                },
            );
            return () => {
                current = false;
            };
        }, [Viewer, attempt]);
        if (Viewer) return <Viewer {...props} />;
        if (failed)
            return (
                <ViewerUnavailable
                    offerReload={attempt > 0}
                    onRetry={() => {
                        setFailed(false);
                        setAttempt(attempt + 1);
                    }}
                />
            );
        return (
            <div className="preview-loading" role="status">
                <Spinner /> {label}
            </div>
        );
    };
}

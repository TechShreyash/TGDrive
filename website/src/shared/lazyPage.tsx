import { lazy, useState, type ComponentType } from "react";
import { ErrorNotice, Spinner } from "./components";

export function PageUnavailable() {
    return (
        <div className="page-load-error">
            <ErrorNotice message="This page could not load. Check your connection and try again." />
            <button
                className="secondary-button"
                type="button"
                onClick={() => window.location.reload()}
            >
                Reload Page
            </button>
        </div>
    );
}

export function PageLoading() {
    return (
        <p className="workspace-loading" role="status">
            <Spinner /> Loading page…
        </p>
    );
}

/**
 * A page or dialog whose script loads when it is first needed. A script that
 * is gone after an update shows `unavailable`, which offers a reload.
 * `preload` fetches it ahead of need, so that it then opens without a pause.
 */
export function lazyPage<Props extends object>(
    load: () => Promise<{ default: ComponentType<Props> }>,
    unavailable: ComponentType<Props> = PageUnavailable,
) {
    let loaded: ComponentType<Props> | undefined;
    const request = async () => {
        const module = await load();
        loaded = module.default;
        return module;
    };
    const Lazy: ComponentType<Props> = lazy(() =>
        request().catch(() => ({ default: unavailable })),
    );
    function LazyPage(props: Props) {
        // Chosen once: changing it later would discard the page's state.
        const [Page] = useState<ComponentType<Props>>(() => loaded ?? Lazy);
        return <Page {...props} />;
    }
    return Object.assign(LazyPage, {
        preload: () => void request().catch(() => {}),
    });
}

/** Run `task` when the browser is idle, soon after the page is usable. */
export function whenIdle(task: () => void): () => void {
    if (typeof window.requestIdleCallback === "function") {
        const id = window.requestIdleCallback(task, { timeout: 4000 });
        return () => window.cancelIdleCallback(id);
    }
    const timer = window.setTimeout(task, 1000);
    return () => window.clearTimeout(timer);
}

import { Component, type ErrorInfo, type ReactNode } from "react";
import { ErrorNotice } from "./components";

export interface ErrorBoundaryProps {
    children: ReactNode;
    /** What failed, for the default message: "This page", "This preview". */
    subject?: string;
    /** A change here, such as another page or file, tries the content again. */
    resetKey?: unknown;
    /** Replaces the default notice and buttons. */
    fallback?: (retry: () => void) => ReactNode;
}

/**
 * Keeps a failure inside one part of the page. The rest stays usable, so an
 * error while drawing a file never blanks the drive or stops its uploads.
 */
export default class ErrorBoundary extends Component<
    ErrorBoundaryProps,
    { failed: boolean; resetKey: unknown }
> {
    state = { failed: false, resetKey: this.props.resetKey };

    static getDerivedStateFromError() {
        return { failed: true };
    }

    static getDerivedStateFromProps(
        { resetKey }: ErrorBoundaryProps,
        state: { failed: boolean; resetKey: unknown },
    ) {
        return Object.is(resetKey, state.resetKey)
            ? null
            : { failed: false, resetKey };
    }

    componentDidCatch(error: unknown, info: ErrorInfo) {
        console.error("TGDrive could not show this content.", error, info);
    }

    retry = () => this.setState({ failed: false });

    render() {
        if (!this.state.failed) return this.props.children;
        if (this.props.fallback) return this.props.fallback(this.retry);
        return (
            <div className="page-load-error">
                <ErrorNotice
                    message={
                        (this.props.subject ?? "This page") +
                        " ran into a problem. Your files are not affected."
                    }
                />
                <div className="error-boundary-actions">
                    <button
                        type="button"
                        className="secondary-button"
                        onClick={this.retry}
                    >
                        Try Again
                    </button>
                    <button
                        type="button"
                        className="text-button"
                        onClick={() => window.location.reload()}
                    >
                        Reload Page
                    </button>
                </div>
            </div>
        );
    }
}

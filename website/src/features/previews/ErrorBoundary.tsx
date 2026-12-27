import { Component, type ErrorInfo, type ReactNode } from "react";

/**
 * Keeps a drawing failure inside one part of the page. Without it React removes
 * the whole app, and with it the uploads that run in this tab.
 */
export default class ErrorBoundary extends Component<
    {
        children: ReactNode;
        /** A change here, such as another file, draws the content again. */
        resetKey?: unknown;
        fallback: (retry: () => void) => ReactNode;
    },
    { failed: boolean; resetKey: unknown }
> {
    state = { failed: false, resetKey: this.props.resetKey };

    static getDerivedStateFromError() {
        return { failed: true };
    }

    static getDerivedStateFromProps(
        { resetKey }: { resetKey?: unknown },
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
        return this.state.failed
            ? this.props.fallback(this.retry)
            : this.props.children;
    }
}

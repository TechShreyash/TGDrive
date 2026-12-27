import BrandLogo from "../shared/BrandLogo";

/** Shown while the session is checked, and while the server cannot be reached. */
export default function StartupScreen({
    error = "",
    onRetry,
}: {
    error?: string;
    onRetry?: () => void;
}) {
    if (error)
        return (
            <main className="startup startup-fallback">
                <BrandLogo size="large" />
                <div role="alert">
                    <strong>Could not reach TGDrive</strong>
                    <p>{error} Trying again automatically.</p>
                </div>
                <button
                    type="button"
                    className="secondary-button"
                    onClick={onRetry}
                >
                    Try Again
                </button>
            </main>
        );
    return (
        <div className="startup" role="status">
            <BrandLogo size="large" />
            <span className="startup-status">
                <span className="startup-pulse" />
                <span className="sr-only">Opening TGDrive…</span>
            </span>
        </div>
    );
}

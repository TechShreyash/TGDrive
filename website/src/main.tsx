import "./app/entryStyles";
import { StrictMode, Suspense } from "react";
import { createRoot } from "react-dom/client";
import App from "./app/App";
import StartupScreen from "./app/StartupScreen";
import DesignSystem from "./shared/DesignSystem";
import ErrorBoundary from "./shared/ErrorBoundary";
import { lazyPage } from "./shared/lazyPage";
import { initializeTheme } from "./shared/theme";

const EmbedView = lazyPage(() => import("./features/shares/EmbedView"));

initializeTheme();
createRoot(document.getElementById("root")!).render(
    <StrictMode>
        <DesignSystem>
            <ErrorBoundary subject="TGDrive">
                {window.location.pathname === "/embed" ? (
                    <Suspense fallback={<StartupScreen />}>
                        <EmbedView />
                    </Suspense>
                ) : (
                    <App />
                )}
            </ErrorBoundary>
        </DesignSystem>
    </StrictMode>,
);

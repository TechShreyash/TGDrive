import type { ReactNode } from "react";
import BrandLogo from "../shared/BrandLogo";
import ThemeControl from "../shared/ThemeControl";
import { ToastNotice as Toast } from "../shared/components";
import type { View } from "../shared/types";
import SidebarLogout from "./SidebarLogout";

export interface RecoveryShellProps {
    view: View;
    demoReadOnly: boolean;
    configLoad: "loading" | "ready" | "error";
    configGate: ReactNode;
    logsPage: ReactNode;
    recoveryContent: ReactNode;
    toast: { message: string; error: boolean } | null;
    onCloseToast: () => void;
    onLoggedOut: () => void;
}

export default function RecoveryShell({
    view,
    demoReadOnly,
    configLoad,
    configGate,
    logsPage,
    recoveryContent,
    toast,
    onCloseToast,
    onLoggedOut,
}: RecoveryShellProps) {
    return (
        <div className="channel-recovery-shell">
            <header className="channel-recovery-topbar">
                <a href="/" className="brand">
                    <BrandLogo />
                </a>
                <div>
                    {!demoReadOnly && (
                        <a
                            className="text-button"
                            href={view === "logs" ? "/" : "/?view=logs"}
                        >
                            {view === "logs" ? "Storage recovery" : "Logs"}
                        </a>
                    )}
                    <ThemeControl />
                    <SidebarLogout onLoggedOut={onLoggedOut} />
                </div>
            </header>
            <main id="main-content" className="channel-recovery-main">
                {view === "logs" ? (
                    <>
                        <h1>Logs</h1>
                        {logsPage}
                    </>
                ) : (
                    <>
                        <h1>Storage recovery</h1>
                        <p className="channel-recovery-intro">
                            File changes are paused. Preserve your backups and
                            ENCRYPTION_KEY. Review the recovery status and
                            available actions below.
                        </p>
                        {configLoad === "ready" ? recoveryContent : configGate}
                    </>
                )}
            </main>
            {toast && <Toast toast={toast} close={onCloseToast} />}
        </div>
    );
}

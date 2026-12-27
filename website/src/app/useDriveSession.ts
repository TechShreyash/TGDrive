import { useCallback, useEffect, useRef, useState } from "react";
import { api, errorMessage } from "../shared/api";
import { saveSessionHint } from "../shared/sessionHint";
import { setTimezone, type View } from "../shared/types";
import { transfers } from "../features/transfers/transfers";
import { keepDemoVisit, startSessionCheck } from "./sessionCheck";
import { startStatusPolling } from "./statusPolling";

export interface DriveConfig {
    max_file_size: number;
    demo_data?: boolean;
    demo_mode?: boolean;
    demo_read_only?: boolean;
    demo_admin?: boolean;
    demo_open?: boolean;
    recovery_only?: boolean;
}

// A visit that ends sooner than this was not kept by the browser.
const VISIT_KEPT_MS = 15_000;

export interface TelegramWarning {
    detail: string;
    reconnecting: boolean;
}

export function deriveTelegramWarning(status: {
    telegram_ready?: boolean;
    demo?: boolean;
    recovery_only?: boolean;
    telegram_issues?: Array<{ code?: string; detail?: string }>;
}): TelegramWarning | null {
    const issues = status.telegram_issues ?? [];
    const detail =
        issues[0]?.detail ||
        (status.telegram_ready === false &&
        !status.demo &&
        !status.recovery_only
            ? "No usable Telegram account is connected. Open Connections and Refresh to check bot tokens, Premium sessions and channel permissions. Existing files and saved upload progress are preserved."
            : "");
    if (!detail) return null;
    return {
        detail,
        reconnecting:
            issues.length > 0 &&
            issues.every((issue) => issue.code === "TELEGRAM_RECONNECTING"),
    };
}

export interface UseDriveSessionOptions {
    isPublic: boolean;
    view: View;
    /** The owner asked for the sign-in form of an open demo. */
    ownerSignIn: boolean;
    hasDeviceUploads: boolean;
    notify: (message: string, error?: boolean) => void;
    onReload: () => void;
    onReloadAfterChange: () => void;
    onEndSessionReset: () => void;
    onSettingsSaved: () => void;
    onDemoFilesReadOnly: () => void;
}

export function useDriveSession({
    isPublic,
    view,
    ownerSignIn,
    hasDeviceUploads,
    notify,
    onReload,
    onReloadAfterChange,
    onEndSessionReset,
    onSettingsSaved,
    onDemoFilesReadOnly,
}: UseDriveSessionOptions) {
    const [authenticated, setAuthenticated] = useState<boolean | null>(null);
    const [sessionError, setSessionError] = useState("");
    const sessionCheck = useRef<ReturnType<typeof startSessionCheck> | null>(
        null,
    );
    const [connectionLost, setConnectionLost] = useState(false);
    const [admissionPaused, setAdmissionPaused] = useState(false);
    const [telegramWarning, setTelegramWarning] =
        useState<TelegramWarning | null>(null);
    const [config, setConfig] = useState<DriveConfig>({
        max_file_size: 0,
        recovery_only: false,
    });
    const demoReadOnly = Boolean(config.demo_read_only ?? config.demo_mode);
    const [configLoad, setConfigLoad] = useState<"loading" | "ready" | "error">(
        "loading",
    );
    const [configError, setConfigError] = useState("");
    const [configReady, setConfigReady] = useState(false);
    const configGeneration = useRef(0);
    const [sessionChecks, setSessionChecks] = useState(0);
    const visitedAt = useRef(-Infinity);
    const ownerSignInNow = useRef(ownerSignIn);
    ownerSignInNow.current = ownerSignIn;
    const openDemo = Boolean(config.demo_open);
    const visiting = authenticated === true && openDemo && demoReadOnly;

    const loadConfig = useCallback(async () => {
        const generation = ++configGeneration.current;
        // Refreshing the same session must not unmount unsaved settings drafts.
        setConfigLoad((current) => (current === "ready" ? current : "loading"));
        setConfigError("");
        try {
            const value = await api.config();
            if (generation !== configGeneration.current) return;
            setConfig(value);
            setTimezone(value.timezone || "");
            setConfigLoad("ready");
            setConfigReady(true);
        } catch (cause) {
            if (generation !== configGeneration.current) return;
            setConfigError(errorMessage(cause));
            setConfigLoad("error");
        }
    }, []);

    const endSession = useCallback(() => {
        setConfig((value) => ({
            ...value,
            demo_read_only: Boolean(value.demo_mode),
            demo_admin: false,
        }));
        onEndSessionReset();
        setConfigLoad("loading");
        setConfigReady(false);
        void loadConfig();
        // Signing out of an open demo returns to a visit, not to the form. A
        // browser that keeps no cookies would otherwise start visits forever.
        const visitAgain =
            openDemo && performance.now() - visitedAt.current > VISIT_KEPT_MS;
        setAuthenticated(visitAgain ? null : false);
        if (visitAgain) setSessionChecks((count) => count + 1);
    }, [loadConfig, onEndSessionReset, openDemo]);

    const onLoginSuccess = useCallback(() => {
        setConfigLoad("loading");
        setConfigReady(false);
        void loadConfig();
        setAuthenticated(true);
        onReload();
    }, [loadConfig, onReload]);

    const deviceUploadPending =
        authenticated === true && !isPublic && hasDeviceUploads;
    useEffect(() => {
        if (!deviceUploadPending) return;
        const beforeUnload = (event: BeforeUnloadEvent) => {
            event.preventDefault();
            event.returnValue = "";
        };
        window.addEventListener("beforeunload", beforeUnload);
        return () => window.removeEventListener("beforeunload", beforeUnload);
    }, [deviceUploadPending]);

    useEffect(() => {
        setConfigLoad("loading");
        setConfigReady(false);
        void loadConfig();
        return () => {
            // oxlint-disable-next-line react-hooks/exhaustive-deps -- monotonic request-generation counter must be incremented on cleanup to invalidate in-flight requests
            ++configGeneration.current;
        };
    }, [isPublic, loadConfig]);

    useEffect(() => {
        setSessionError("");
        if (isPublic) {
            setAuthenticated(false);
            return;
        }
        const check = startSessionCheck(
            (signedIn) => {
                setSessionError("");
                setAuthenticated(signedIn);
            },
            setSessionError,
            ownerSignInNow.current
                ? undefined
                : () => (visitedAt.current = performance.now()),
        );
        sessionCheck.current = check;
        return () => {
            sessionCheck.current = null;
            check.stop();
        };
    }, [isPublic, sessionChecks]);
    const extendVisit = visiting && !isPublic && !ownerSignIn;
    useEffect(() => (extendVisit ? keepDemoVisit() : undefined), [extendVisit]);
    const retrySession = useCallback(() => sessionCheck.current?.retry(), []);

    // During storage recovery the server refuses every listing.
    const canListFiles = authenticated && !config.recovery_only;
    useEffect(() => {
        if (canListFiles !== null && !isPublic) saveSessionHint(canListFiles);
    }, [canListFiles, isPublic]);

    useEffect(() => {
        setConnectionLost(false);
        if (authenticated !== true || isPublic) {
            setAdmissionPaused(false);
            setTelegramWarning(null);
            return;
        }
        return startStatusPolling(
            (status) => {
                setAdmissionPaused(Boolean(status.admission_paused));
                setTelegramWarning((current) => {
                    const next = deriveTelegramWarning(status);
                    return next?.detail === current?.detail &&
                        next?.reconnecting === current?.reconnecting
                        ? current
                        : next;
                });
            },
            (connected) => {
                setConnectionLost(!connected);
                // Files can have changed while the server was out of reach.
                if (connected) onReload();
            },
        );
    }, [authenticated, isPublic, onReload]);

    useEffect(() => {
        const saved = (event: Event) => {
            const detail = (
                event as CustomEvent<{ admission_paused?: boolean }>
            ).detail;
            setAdmissionPaused(Boolean(detail?.admission_paused));
            onSettingsSaved();
        };
        window.addEventListener("tgdrive:settings-saved", saved);
        return () =>
            window.removeEventListener("tgdrive:settings-saved", saved);
    }, [onSettingsSaved]);

    useEffect(() => {
        transfers.setAdmissionPaused(admissionPaused);
    }, [admissionPaused]);

    useEffect(() => {
        transfers.setEnabled(
            authenticated === true && !isPublic && !config.recovery_only,
        );
        return () => transfers.setEnabled(false);
    }, [authenticated, isPublic, config.recovery_only]);

    useEffect(() => {
        const expired = () => {
            endSession();
            if (!visiting)
                notify("Your session expired. Log in to continue.", true);
        };
        const filesChanged = (event: Event) => {
            if (
                view === "trash" &&
                (event as CustomEvent<{ deletion?: boolean }>).detail?.deletion
            )
                onReloadAfterChange();
            else onReload();
        };
        window.addEventListener("tgdrive:auth-required", expired);
        window.addEventListener("tgdrive:files-changed", filesChanged);
        return () => {
            window.removeEventListener("tgdrive:auth-required", expired);
            window.removeEventListener("tgdrive:files-changed", filesChanged);
        };
    }, [endSession, notify, onReload, onReloadAfterChange, view, visiting]);

    useEffect(() => {
        const refused = () => onDemoFilesReadOnly();
        window.addEventListener("tgdrive:demo-files-read-only", refused);
        return () =>
            window.removeEventListener("tgdrive:demo-files-read-only", refused);
    }, [onDemoFilesReadOnly]);

    return {
        authenticated,
        sessionError,
        retrySession,
        connectionLost,
        config,
        demoReadOnly,
        openDemo,
        configLoad,
        configError,
        configReady,
        admissionPaused,
        telegramWarning,
        loadConfig,
        endSession,
        onLoginSuccess,
    };
}

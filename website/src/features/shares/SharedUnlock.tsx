import {
    Button,
    Paper,
    PasswordInput,
    Stack,
    Text,
    Title,
} from "@mantine/core";
import { Link2Off, LockKeyhole } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { ApiError, request } from "../../shared/api";
import BrandLogo from "../../shared/BrandLogo";
import { publicShareFailure } from "./shareOutcome";
import "./SharedUnlock.css";

export default function SharedUnlock({
    auth,
    embed = false,
    inline = false,
    needsTopLevel = false,
    onUnlocked,
}: {
    auth: string;
    embed?: boolean;
    inline?: boolean;
    needsTopLevel?: boolean;
    onUnlocked: () => void;
}) {
    const inFrame = embed && window.parent !== window;
    const [password, setPassword] = useState("");
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState("");
    const [unavailable, setUnavailable] = useState("");
    const titleId = useId();
    const Wrapper = inline ? "div" : "main";
    const passwordField = useRef<HTMLInputElement>(null);
    const unavailableNotice = useRef<HTMLParagraphElement>(null);
    useEffect(() => {
        if (unavailable) unavailableNotice.current?.focus();
    }, [unavailable]);
    async function unlock() {
        setBusy(true);
        setError("");
        try {
            await request(
                "/api/v1/shared/unlock",
                { auth, password, embedded: inFrame },
                {
                    notifySessionExpiry: false,
                },
            );
            setPassword("");
            onUnlocked();
        } catch (cause) {
            const failure = publicShareFailure(cause);
            const incorrect =
                cause instanceof ApiError &&
                cause.code === "SHARE_PASSWORD_INCORRECT";
            setPassword("");
            if (!incorrect && failure.kind === "unavailable") {
                setUnavailable(failure.message);
            } else {
                setError(
                    incorrect
                        ? "Incorrect share password."
                        : cause instanceof ApiError && cause.status === 429
                          ? "Try again shortly."
                          : failure.message,
                );
                passwordField.current?.focus();
            }
        } finally {
            setBusy(false);
        }
    }
    return (
        <Wrapper
            id={inline ? undefined : "main-content"}
            className={
                "shared-unlock" +
                (inFrame ? " shared-unlock-framed" : "") +
                (inline ? " shared-unlock-inline" : "")
            }
        >
            {!inFrame && !inline && (
                <div className="shared-unlock-brand">
                    <BrandLogo />
                </div>
            )}
            <Paper
                component="section"
                aria-labelledby={titleId}
                className="shared-unlock-panel"
            >
                <div className="shared-unlock-intro">
                    <span className="shared-unlock-icon">
                        {unavailable ? (
                            <Link2Off size={21} aria-hidden="true" />
                        ) : (
                            <LockKeyhole size={21} aria-hidden="true" />
                        )}
                    </span>
                    <div>
                        <Title order={inline ? 3 : 1} id={titleId}>
                            {unavailable
                                ? "Shared Item Unavailable"
                                : "Password-protected link"}
                        </Title>
                        <Text
                            size="sm"
                            c="var(--muted)"
                            role={unavailable ? "alert" : undefined}
                            tabIndex={unavailable ? -1 : undefined}
                            ref={unavailableNotice}
                        >
                            {unavailable ||
                                (needsTopLevel
                                    ? "Your browser could not keep the unlock in this embed. Open the link in a new tab to continue."
                                    : "Enter the password from the person who shared this link.")}
                        </Text>
                    </div>
                </div>
                {unavailable ? null : needsTopLevel ? (
                    <Button
                        component="a"
                        className="primary-button"
                        href={window.location.href}
                        target="_blank"
                        rel="noopener"
                        fullWidth
                    >
                        Open in a new tab
                    </Button>
                ) : (
                    <form
                        onSubmit={(event) => {
                            event.preventDefault();
                            if (!busy && password) void unlock();
                        }}
                    >
                        <Stack gap="md">
                            <PasswordInput
                                ref={passwordField}
                                label="Share password"
                                size="md"
                                value={password}
                                maxLength={255}
                                autoComplete="off"
                                autoCapitalize="none"
                                spellCheck={false}
                                required
                                withAsterisk={false}
                                aria-invalid={Boolean(error)}
                                rightSectionWidth={44}
                                readOnly={busy}
                                description={error || undefined}
                                descriptionProps={{
                                    role: "alert",
                                    c: "var(--danger)",
                                    mt: 8,
                                }}
                                inputWrapperOrder={[
                                    "label",
                                    "input",
                                    "description",
                                ]}
                                onChange={(event) => {
                                    setPassword(event.currentTarget.value);
                                    if (error) setError("");
                                }}
                            />
                            <Button
                                type="submit"
                                className="primary-button"
                                size="md"
                                loading={busy}
                            >
                                Open shared link
                            </Button>
                            {inFrame && (
                                <a
                                    href={window.location.href}
                                    target="_blank"
                                    rel="noopener"
                                    className="inline-link shared-unlock-outside"
                                >
                                    Open in a new tab
                                </a>
                            )}
                        </Stack>
                    </form>
                )}
            </Paper>
        </Wrapper>
    );
}

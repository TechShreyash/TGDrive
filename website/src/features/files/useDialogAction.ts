import { useRef, useState } from "react";
import { errorMessage } from "../../shared/api";

export function useDialogAction(onClose: () => void) {
    const [busy, setBusy] = useState(false);
    const running = useRef(false);
    const [error, setError] = useState("");

    const close = () => {
        if (!busy) onClose();
    };

    const run = async (task: () => Promise<void>) => {
        if (running.current) return;
        running.current = true;
        setBusy(true);
        setError("");
        try {
            await task();
        } catch (cause) {
            setError(errorMessage(cause));
        } finally {
            running.current = false;
            setBusy(false);
        }
    };

    return { busy, error, close, run };
}

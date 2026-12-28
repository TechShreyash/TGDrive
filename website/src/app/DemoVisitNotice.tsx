import { useState } from "react";
import { Users, X } from "lucide-react";

const KEY = "tgdrive.demo-notice";

function dismissed() {
    try {
        return window.localStorage.getItem(KEY) === "dismissed";
    } catch {
        return false;
    }
}

/** Visitors reach a shared drive without a password, so say who can see it. */
export default function DemoVisitNotice() {
    const [hidden, setHidden] = useState(dismissed);
    if (hidden) return null;
    return (
        <aside className="demo-visit-notice" aria-label="Public demo">
            <Users size={18} aria-hidden="true" />
            <p>
                <strong>This is a public demo.</strong> Every visitor can open,
                change and delete the files here, so use sample files only.
            </p>
            <button
                type="button"
                className="icon-button"
                aria-label="Dismiss demo notice"
                onClick={() => {
                    setHidden(true);
                    try {
                        window.localStorage.setItem(KEY, "dismissed");
                    } catch {
                        // Without storage, the notice returns on the next visit.
                    }
                }}
            >
                <X size={16} aria-hidden="true" />
            </button>
        </aside>
    );
}

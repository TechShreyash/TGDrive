import { LogIn } from "lucide-react";

/** Visitors of an open demo have no password, so this replaces Log Out. */
export default function OwnerSignIn({ onOpen }: { onOpen: () => void }) {
    return (
        <a
            className="sidebar-logout"
            href="/?signin=1"
            title="Sign in with the demo administrator password"
            onClick={(event) => {
                // A new tab or window opens the link itself.
                if (event.metaKey || event.ctrlKey || event.shiftKey) return;
                event.preventDefault();
                onOpen();
            }}
        >
            <LogIn size={18} aria-hidden="true" />
            Owner sign-in
        </a>
    );
}

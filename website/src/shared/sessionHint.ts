const KEY = "tgdrive.signed-in";

/** Whether this browser was signed in when it last checked. Never proof of access. */
export function sessionHint(): boolean {
    try {
        return window.localStorage.getItem(KEY) === "1";
    } catch {
        return false;
    }
}

export function saveSessionHint(signedIn: boolean) {
    try {
        if (signedIn) window.localStorage.setItem(KEY, "1");
        else window.localStorage.removeItem(KEY);
    } catch {
        // Without storage, the first listing waits for the session check.
    }
}

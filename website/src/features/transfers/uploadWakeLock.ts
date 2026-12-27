/** Keeps the screen on while this page sends files. Phones suspend a page once it is off. */
export class UploadWakeLock {
    private wanted = false;
    private pending = false;
    private lock: WakeLockSentinel | undefined;

    set(wanted: boolean) {
        if (this.wanted === wanted) return;
        this.wanted = wanted;
        if (typeof document === "undefined") return;
        if (wanted) {
            // The browser drops the lock whenever the page is hidden.
            document.addEventListener("visibilitychange", this.acquire);
            this.acquire();
            return;
        }
        document.removeEventListener("visibilitychange", this.acquire);
        this.release();
    }

    private acquire = () => {
        if (
            this.pending ||
            document.visibilityState !== "visible" ||
            (this.lock && !this.lock.released)
        )
            return;
        const request = globalThis.navigator?.wakeLock?.request("screen");
        if (!request) return;
        this.pending = true;
        request
            .then((lock) => {
                this.lock = lock;
            })
            .catch(() => {
                /* Low battery or browser policy can refuse. The upload still runs. */
            })
            .finally(() => {
                this.pending = false;
                if (!this.wanted) this.release();
            });
    };

    private release() {
        void this.lock?.release().catch(() => {});
        this.lock = undefined;
    }
}

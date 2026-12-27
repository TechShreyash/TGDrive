const FIRST_MS = 3000;
const LIMIT_MS = 60000;

/** How long to wait after the given number of failures in a row: 3, 6, 12 … 60 s. */
export function backoffDelay(failures: number): number {
    return Math.min(LIMIT_MS, FIRST_MS * 2 ** Math.max(0, failures - 1));
}

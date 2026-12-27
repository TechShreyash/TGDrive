export interface RowBox {
    left: number;
    top: number;
}

/** Letters typed closer together than this belong to one name. */
const TYPING_PAUSE_MS = 700;

/**
 * The row a key moves to, or null when the key does not move. A grid has no
 * fixed column count, so Up and Down use where its tiles are on screen.
 */
export function movedRow(
    key: string,
    index: number,
    count: number,
    boxes?: readonly RowBox[],
): number | null {
    const last = count - 1;
    if (key === "Home") return 0;
    if (key === "End") return last;
    if (!boxes) {
        if (key === "ArrowUp") return Math.max(0, index - 1);
        if (key === "ArrowDown") return Math.min(last, index + 1);
        return null;
    }
    if (key === "ArrowLeft") return Math.max(0, index - 1);
    if (key === "ArrowRight") return Math.min(last, index + 1);
    if (key !== "ArrowUp" && key !== "ArrowDown") return null;
    const from = boxes[index];
    if (!from) return null;
    const direction = key === "ArrowDown" ? 1 : -1;
    let best = index;
    let bestRow = Infinity;
    let bestShift = Infinity;
    boxes.forEach((box, candidate) => {
        const row = Math.round((box.top - from.top) * direction);
        const shift = Math.abs(box.left - from.left);
        if (row <= 1 || row > bestRow) return;
        if (row < bestRow || shift < bestShift) {
            best = candidate;
            bestRow = row;
            bestShift = shift;
        }
    });
    return best;
}

/** Type a name to find it. One letter typed again goes to the next match. */
export function createTypeToFind(now: () => number = () => Date.now()) {
    let typed = "";
    let last = -Infinity;
    const typing = () => now() - last < TYPING_PAUSE_MS;
    return {
        /** Whether a space continues a name instead of selecting a row. */
        typing,
        find(
            character: string,
            names: readonly string[],
            index: number,
        ): number | null {
            typed = (typing() ? typed : "") + character.toLocaleLowerCase();
            last = now();
            const search = (text: string, start: number) => {
                for (let step = 0; step < names.length; step++) {
                    const row = (start + step) % names.length;
                    if (names[row]?.toLocaleLowerCase().startsWith(text))
                        return row;
                }
                return null;
            };
            const letter = [...typed][0] ?? "";
            const repeated = [...typed].every((entry) => entry === letter);
            if (typed !== letter) {
                const found = search(typed, index);
                if (found !== null || !repeated) return found;
            }
            return search(letter, index + 1);
        },
    };
}

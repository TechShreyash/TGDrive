/** Files that open in the player. The same files show their watch progress. */
export const PLAYER_VIDEO_FORMATS: ReadonlySet<string> = new Set([
    "mp4",
    "mkv",
    "webm",
    "mov",
    "ogv",
    "m4v",
    "avi",
    "mpeg",
    "mpg",
    "3gp",
    "m2ts",
    "flv",
    "wmv",
    "asf",
    "vob",
]);

export function opensInPlayer(name: string): boolean {
    return PLAYER_VIDEO_FORMATS.has(
        name.split(".").at(-1)?.toLowerCase() || "",
    );
}

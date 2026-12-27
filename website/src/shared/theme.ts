export type ThemePreference = "light" | "dark" | "system";
export const THEME_STORAGE_KEY = "tgdrive.appearance";
export const THEME_CHANGE_EVENT = "tgdrive:appearance-changed";
/** The page background (--canvas), also used for the browser's own bars. */
export const THEME_COLORS = { light: "#f2f5fa", dark: "#11161e" } as const;

export function resolveTheme(preference: ThemePreference, darkDevice: boolean) {
    return preference === "system"
        ? darkDevice
            ? "dark"
            : "light"
        : preference;
}
export function readThemePreference(
    storage?: Pick<Storage, "getItem">,
): ThemePreference {
    try {
        const value = (storage || window.localStorage).getItem(
            THEME_STORAGE_KEY,
        );
        return value === "light" || value === "dark" ? value : "system";
    } catch {
        return "system";
    }
}
export function saveThemePreference(preference: ThemePreference) {
    try {
        window.localStorage.setItem(THEME_STORAGE_KEY, preference);
    } catch {
        /* The current tab still applies the choice when browser storage is blocked. */
    }
    window.dispatchEvent(
        new CustomEvent(THEME_CHANGE_EVENT, { detail: preference }),
    );
}
export function applyThemePreference(preference: ThemePreference) {
    const theme = resolveTheme(
        preference,
        window.matchMedia("(prefers-color-scheme: dark)").matches,
    );
    document.documentElement.dataset.theme = theme;
    document.documentElement.dataset.themePreference = preference;
    document.documentElement.style.colorScheme = theme;
    document
        .querySelector('meta[name="theme-color"]')
        ?.setAttribute("content", THEME_COLORS[theme]);
}
export function initializeTheme() {
    applyThemePreference(readThemePreference());
}

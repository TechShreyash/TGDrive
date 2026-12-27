import { readFileSync } from "node:fs";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
    initializeTheme,
    readThemePreference,
    resolveTheme,
    THEME_COLORS,
    THEME_STORAGE_KEY,
} from "./theme";

const read = (path: string) =>
    readFileSync(new URL("../../" + path, import.meta.url), "utf8");

/** WCAG contrast between two #rrggbb colours. */
function contrast(first: string, second: string) {
    const [light = 0, dark = 0] = [first, second]
        .map((color) => {
            const [red = 0, green = 0, blue = 0] = [1, 3, 5].map((start) => {
                const part = parseInt(color.slice(start, start + 2), 16) / 255;
                return part <= 0.04045
                    ? part / 12.92
                    : ((part + 0.055) / 1.055) ** 2.4;
            });
            return 0.2126 * red + 0.7152 * green + 0.0722 * blue;
        })
        .sort((a, b) => b - a);
    return (light + 0.05) / (dark + 0.05);
}
describe("appearance preferences", () => {
    it("respects explicit choices and follows the device only in system mode", () => {
        expect(resolveTheme("light", true)).toBe("light");
        expect(resolveTheme("dark", false)).toBe("dark");
        expect(resolveTheme("system", true)).toBe("dark");
        expect(resolveTheme("system", false)).toBe("light");
    });
    it("accepts only known saved choices and tolerates blocked storage", () => {
        expect(
            readThemePreference({
                getItem: (key) => (key === THEME_STORAGE_KEY ? "dark" : null),
            }),
        ).toBe("dark");
        expect(readThemePreference({ getItem: () => "light" })).toBe("light");
        expect(readThemePreference({ getItem: () => "unexpected" })).toBe(
            "system",
        );
        expect(
            readThemePreference({
                getItem: () => {
                    throw new Error("blocked");
                },
            }),
        ).toBe("system");
    });
});

describe("the script that runs before the first paint", () => {
    afterEach(() => vi.unstubAllGlobals());

    /** Runs `apply` in a page and returns what it changed. */
    function appearance(
        apply: () => void,
        saved: string | null | Error,
        darkDevice: boolean,
    ) {
        const root = {
            dataset: {} as Record<string, string>,
            style: { colorScheme: "" },
        };
        let color = "";
        vi.stubGlobal("window", {
            localStorage: {
                getItem: (key: string) => {
                    if (saved instanceof Error) throw saved;
                    return key === THEME_STORAGE_KEY ? saved : null;
                },
            },
            matchMedia: () => ({ matches: darkDevice }),
        });
        vi.stubGlobal("document", {
            documentElement: root,
            querySelector: () => ({
                setAttribute: (_name: string, value: string) => {
                    color = value;
                },
            }),
        });
        apply();
        return [root.dataset.theme, root.style.colorScheme, color];
    }

    it.each(["light", "dark", null, "unexpected", new Error("blocked")])(
        "agrees with the application when %s is saved",
        (saved) => {
            const early = new Function(read("public/static/js/theme.js"));
            for (const darkDevice of [false, true]) {
                const first = appearance(() => early(), saved, darkDevice);
                expect(first).toEqual(
                    appearance(initializeTheme, saved, darkDevice),
                );
                expect(first[2]).toBe(
                    THEME_COLORS[first[0] as keyof typeof THEME_COLORS],
                );
            }
        },
    );
});

describe("colour tokens", () => {
    const styles = read("src/app/style.css");
    const token = (name: string) => {
        const match = new RegExp(
            `--${name}: light-dark\\((#\\w{6}), (#\\w{6})\\)`,
        ).exec(styles);
        return { light: match?.[1] ?? "", dark: match?.[2] ?? "" };
    };

    it("uses the page background for the browser's bars", () => {
        expect(token("canvas")).toEqual(THEME_COLORS);
        expect(read("index.html")).toContain(
            `<meta name="theme-color" content="${THEME_COLORS.light}" />`,
        );
    });

    it("draws field borders at 3:1 or more on every surface", () => {
        const line = token("input-line");
        for (const surface of [
            "canvas",
            "surface",
            "surface-raised",
            "surface-subtle",
        ])
            for (const theme of ["light", "dark"] as const)
                expect(
                    contrast(line[theme], token(surface)[theme]),
                    `${surface}, ${theme}`,
                ).toBeGreaterThanOrEqual(3);
    });
});

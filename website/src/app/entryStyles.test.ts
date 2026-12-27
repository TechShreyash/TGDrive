import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { basename, dirname, join, normalize } from "node:path";
import { fileURLToPath } from "node:url";
import { expect, it } from "vitest";

const src = fileURLToPath(new URL("..", import.meta.url));
const mantine = join(src, "../node_modules/@mantine/core");
const files = (folder: string): string[] =>
    readdirSync(folder).flatMap((name) => {
        const path = join(folder, name);
        return statSync(path).isDirectory() ? files(path) : [path];
    });

/** Components named in `import { … } from "@mantine/core"` anywhere in src. */
function usedComponents(): Set<string> {
    const names = new Set<string>();
    for (const file of files(src)) {
        if (!/\.tsx?$/.test(file)) continue;
        const imports = readFileSync(file, "utf8").matchAll(
            /import\s*\{([^}]*)\}\s*from\s*"@mantine\/core"/g,
        );
        for (const [, list = ""] of imports)
            for (const name of list.split(","))
                if (/^\s*[A-Z]\w*\s*$/.test(name)) names.add(name.trim());
    }
    return names;
}

/** Stylesheets of a component and of everything it renders. */
function requiredStyles(components: Set<string>): Set<string> {
    const modules = files(join(mantine, "esm"));
    const seen = new Set<string>();
    const styles = new Set<string>();
    const visit = (file: string) => {
        if (seen.has(file) || !existsSync(file)) return;
        seen.add(file);
        const [, style] = /([^/\\]+)\.module(?:\.css)?\.mjs$/.exec(file) ?? [];
        if (style) {
            styles.add(style + ".css");
            return;
        }
        for (const [, path = ""] of readFileSync(file, "utf8").matchAll(
            /(?:import|export)[^"']*?["'](\.[^"']+)["']/g,
        ))
            visit(normalize(join(dirname(file), path)));
    };
    for (const name of components) {
        const file = modules.find((path) => basename(path) === name + ".mjs");
        expect(file, name).toBeDefined();
        visit(file!);
    }
    return styles;
}

it("loads the stylesheet of every Mantine component in use, in library order", () => {
    const entry = readFileSync(join(src, "app/entryStyles.ts"), "utf8");
    const loaded = [
        ...entry.matchAll(/"@mantine\/core\/styles\/(.+?\.css)"/g),
    ].map(([, name = ""]) => name);
    const required = requiredStyles(usedComponents());
    expect(required.size).toBeGreaterThan(10);
    expect([...required].filter((name) => !loaded.includes(name))).toEqual([]);

    const library = readFileSync(join(mantine, "styles.css"), "utf8");
    const positions = loaded.map((name) =>
        library.indexOf(
            readFileSync(join(mantine, "styles", name), "utf8")
                .trim()
                .slice(0, 400),
        ),
    );
    expect(positions).not.toContain(-1);
    expect(positions).toEqual([...positions].sort((a, b) => a - b));
});

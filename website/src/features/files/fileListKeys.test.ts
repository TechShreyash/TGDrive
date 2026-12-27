import { describe, expect, it } from "vitest";
import { createTypeToFind, movedRow } from "./fileListKeys";

describe("moving between rows", () => {
    it("steps through a list and stops at its ends", () => {
        expect(movedRow("ArrowDown", 0, 3)).toBe(1);
        expect(movedRow("ArrowDown", 2, 3)).toBe(2);
        expect(movedRow("ArrowUp", 0, 3)).toBe(0);
        expect(movedRow("Home", 2, 3)).toBe(0);
        expect(movedRow("End", 0, 3)).toBe(2);
        expect(movedRow("ArrowRight", 0, 3)).toBeNull();
        expect(movedRow("PageDown", 0, 3)).toBeNull();
    });

    it("goes to the tile above or below, across sections of a grid", () => {
        // Two folders, then a heading, then files in rows of three.
        const boxes = [
            { left: 0, top: 0 },
            { left: 100, top: 0 },
            { left: 0, top: 160 },
            { left: 100, top: 160 },
            { left: 200, top: 160 },
            { left: 0, top: 260 },
        ];
        const move = (key: string, index: number) =>
            movedRow(key, index, boxes.length, boxes);
        expect(move("ArrowDown", 1)).toBe(3);
        expect(move("ArrowUp", 4)).toBe(1);
        expect(move("ArrowDown", 4)).toBe(5);
        expect(move("ArrowDown", 5)).toBe(5);
        expect(move("ArrowUp", 0)).toBe(0);
        expect(move("ArrowRight", 1)).toBe(2);
        expect(move("ArrowLeft", 0)).toBe(0);
    });
});

describe("typing to find a name", () => {
    const names = ["Photos", "Plans", "Plan B", "Notes", "pp.txt"];
    const typist = () => {
        let time = 0;
        const keys = createTypeToFind(() => time);
        return {
            wait: (ms: number) => (time += ms),
            type: (text: string, index: number) => {
                let found: number | null = index;
                for (const letter of text)
                    found = keys.find(letter, names, found ?? index);
                return found;
            },
            typing: keys.typing,
        };
    };

    it("finds a longer name while the letters follow each other", () => {
        expect(typist().type("plan b", 0)).toBe(2);
        expect(typist().type("nothing", 0)).toBeNull();
    });

    it("starts a new name after a pause", () => {
        const keys = typist();
        expect(keys.type("p", 3)).toBe(4);
        expect(keys.typing()).toBe(true);
        keys.wait(700);
        expect(keys.typing()).toBe(false);
        expect(keys.type("n", 4)).toBe(3);
    });

    it("steps through names with the same first letter", () => {
        const keys = typist();
        expect(keys.type("n", 3)).toBe(3);
        keys.wait(1000);
        expect(keys.type("p", 0)).toBe(1);
        keys.wait(1000);
        expect(keys.type("p", 1)).toBe(2);
        // Typed quickly, "pp" is a name of its own.
        expect(keys.type("p", 2)).toBe(4);
    });
});

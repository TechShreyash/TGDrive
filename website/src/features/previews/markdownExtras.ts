/**
 * Tables, task lists and strikethrough, which plain Markdown does not have.
 * The renderer already knows how to draw them, so this only marks them.
 */
interface Node {
    type: string;
    value?: string;
    children?: Node[];
    position?: {
        start: { offset?: number };
        end: { offset?: number };
    };
    /** On a list item: whether its task is done. */
    checked?: boolean | null;
    /** On a table: the text alignment of each column. */
    align?: (string | null)[];
}
type ParseText = (text: string) => Node;

/** Stands in for "\\|" while a row is split. The parser never returns it. */
const ESCAPED_PIPE = "\0";
const DIVIDER_CELL = /^:?-+:?$/;
const QUOTE_MARKS = /^[ \t]*(?:>[ \t]?)+/;
const TASK = /^\[([ xX])\][ \t\n]+/;
const MARK = "~~";
/** Without one of these marks, a cell is plain text and needs no parser. */
const CELL_MARKS = /[\\`*_[\]<&]/;

/** Split a table row. A backslash keeps a pipe inside its cell. */
function cellsOf(line: string): string[] {
    const cells = line
        .trim()
        .replace(/^\|/, "")
        .replaceAll("\\|", ESCAPED_PIPE)
        .split("|")
        .map((cell) => cell.trim().replaceAll(ESCAPED_PIPE, "|"));
    if (cells.length > 1 && cells.at(-1) === "") cells.pop();
    return cells;
}

function columnsOf(header: string, divider: string) {
    if (!header.includes("|") || !/^[|:\- \t]+$/.test(divider)) return null;
    const cells = cellsOf(divider);
    if (
        !cells.every((cell) => DIVIDER_CELL.test(cell)) ||
        cellsOf(header).length !== cells.length
    )
        return null;
    return cells.map((cell) => {
        const end = cell.endsWith(":");
        if (cell.startsWith(":")) return end ? "center" : "left";
        return end ? "right" : null;
    });
}

/** Offsets into another text would point at the wrong part of the file. */
function withoutPositions(nodes: Node[]): Node[] {
    for (const node of nodes) {
        delete node.position;
        if (node.children) withoutPositions(node.children);
    }
    return nodes;
}

function inlineNodes(text: string, parse: ParseText): Node[] {
    if (!text) return [];
    if (!CELL_MARKS.test(text)) return [{ type: "text", value: text }];
    // The dot keeps "# x" or "- x" from starting a heading or a list.
    const nodes = withoutPositions(
        parse("." + text).children?.[0]?.children ?? [],
    );
    const [first, ...rest] = nodes;
    if (first?.type !== "text" || !first.value) return nodes;
    const value = first.value.slice(1);
    return value ? [{ ...first, value }, ...rest] : rest;
}

/** The table that a paragraph holds, and the text before it. */
function tableOf(
    paragraph: Node,
    source: string,
    quoted: boolean,
    parse: ParseText,
): Node[] | null {
    const text = source.slice(
        paragraph.position?.start.offset ?? 0,
        paragraph.position?.end.offset ?? 0,
    );
    if (!text.includes("|") || !text.includes("\n")) return null;
    const lines = text
        .split(/\r\n|\n|\r/)
        .map((line) => (quoted ? line.replace(QUOTE_MARKS, "") : line));
    for (let index = 0; index + 1 < lines.length; index++) {
        const align = columnsOf(lines[index]!, lines[index + 1]!.trim());
        if (!align) continue;
        const rows = [lines[index]!, ...lines.slice(index + 2)].map((line) => {
            const cells = cellsOf(line);
            return {
                type: "tableRow",
                children: align.map((_, column) => ({
                    type: "tableCell",
                    children: inlineNodes(cells[column] ?? "", parse),
                })),
            };
        });
        const before = lines.slice(0, index).join("\n");
        return [
            ...withoutPositions(before ? (parse(before).children ?? []) : []),
            { type: "table", align, children: rows },
        ];
    }
    return null;
}

function markTask(item: Node) {
    const text = item.children?.[0]?.children?.[0];
    if (item.children?.[0]?.type !== "paragraph" || text?.type !== "text")
        return;
    const task = TASK.exec(text.value ?? "");
    if (!task) return;
    item.checked = task[1] !== " ";
    text.value = text.value!.slice(task[0].length);
}

/** Wrap what stands between two "~~" in one paragraph, heading or cell. */
function strikeThrough(children: Node[], source: string): Node[] {
    const done: Node[] = [];
    let opened = -1;
    for (const child of children) {
        const raw = source.slice(
            child.position?.start.offset ?? 0,
            child.position?.end.offset ?? 0,
        );
        if (
            child.type !== "text" ||
            !child.value?.includes(MARK) ||
            child.value.includes("~~~") ||
            raw.includes("\\~")
        ) {
            done.push(child);
            continue;
        }
        child.value.split(MARK).forEach((value, index, pieces) => {
            if (index > 0) {
                const closes = opened >= 0 && !/\s$/.test(pieces[index - 1]!);
                if (closes && done.length > opened + 1) {
                    const inside = done.splice(opened).slice(1);
                    done.push({ type: "delete", children: inside });
                    opened = -1;
                } else {
                    if (opened < 0 && !/^\s/.test(value)) opened = done.length;
                    // Kept as text until its closing mark is found.
                    done.push({ type: "text", value: MARK });
                }
            }
            if (value) done.push({ type: "text", value });
        });
    }
    return done;
}

function extend(
    parent: Node,
    source: string,
    quoted: boolean,
    parse: ParseText,
) {
    if (!parent.children) return;
    if (parent.type === "listItem") markTask(parent);
    parent.children = parent.children.flatMap((child) => {
        const table =
            child.type === "paragraph" && tableOf(child, source, quoted, parse);
        return table || [child];
    });
    if (parent.children.some((child) => child.type === "text"))
        parent.children = strikeThrough(parent.children, source);
    for (const child of parent.children)
        extend(child, source, quoted || child.type === "blockquote", parse);
}

export function markdownExtras(this: { parse: (text: string) => unknown }) {
    const parse: ParseText = (text) => this.parse(text) as Node;
    return (tree: unknown, file: { toString(): string }) =>
        extend(tree as Node, String(file), false, parse);
}

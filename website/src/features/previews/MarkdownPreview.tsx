import { Button } from "@mantine/core";
import { useMemo, useState } from "react";
import Markdown from "react-markdown";
import { isCostlyMarkdown } from "./markdownCost";
import { markdownExtras } from "./markdownExtras";
import "./MarkdownPreview.css";

const EXTRAS = [markdownExtras];

export default function MarkdownPreview({
    text,
    name,
    truncated,
}: {
    text: string;
    name: string;
    truncated?: boolean;
}) {
    const costly = useMemo(() => isCostlyMarkdown(text), [text]);
    const [source, setSource] = useState(costly);
    return (
        <div className="text-preview markdown-reader">
            <div className="preview-document-toolbar">
                <span>Markdown · Read-only</span>
                <Button
                    type="button"
                    variant="subtle"
                    size="compact-sm"
                    className="markdown-source-toggle"
                    aria-pressed={costly ? undefined : source}
                    onClick={() => setSource((show) => !show)}
                >
                    {costly && source ? "Show rendered" : "Show source"}
                </Button>
            </div>
            {costly && source && (
                <p className="preview-limit" role="status">
                    Showing the source, because rendering this file could slow
                    down this page.
                </p>
            )}
            {truncated && (
                <p className="preview-limit" role="status">
                    Showing the first 256 KB. Download the original for the
                    complete file.
                </p>
            )}
            {source ? (
                <pre
                    className="wrap-lines"
                    tabIndex={0}
                    role="region"
                    aria-label={"Source of " + name}
                >
                    <code>{text}</code>
                </pre>
            ) : (
                <article
                    className="markdown-preview"
                    aria-label={"Contents of " + name}
                >
                    <Markdown
                        skipHtml
                        remarkPlugins={EXTRAS}
                        components={{
                            a: ({ children }) => <span>{children}</span>,
                            img: ({ alt }) => (alt ? <span>{alt}</span> : null),
                            // A wide table scrolls by itself, also with the keyboard.
                            table: ({ children }) => (
                                <div
                                    className="markdown-table"
                                    role="region"
                                    aria-label="Table"
                                    tabIndex={0}
                                >
                                    <table>{children}</table>
                                </div>
                            ),
                            input: ({ checked }) => (
                                <input
                                    type="checkbox"
                                    checked={Boolean(checked)}
                                    disabled
                                    aria-label={checked ? "Done" : "To do"}
                                />
                            ),
                        }}
                    >
                        {text}
                    </Markdown>
                </article>
            )}
        </div>
    );
}

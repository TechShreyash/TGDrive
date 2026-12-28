import { startTransition, useEffect, useMemo, useState } from "react";
import type { Token } from "./highlight";

export function displayText(text: string, language?: string): string {
    if (language?.toLowerCase() === "json") {
        try {
            const formatted = JSON.stringify(JSON.parse(text), null, 2);
            return formatted.length <= 524288 ? formatted : text;
        } catch {
            /* Keep incomplete/invalid JSON readable. */
        }
    }
    return text;
}

/** Source text, shown at once and coloured when its language is known. */
export default function CodeText({
    text,
    language,
}: {
    text: string;
    language?: string;
}) {
    const shown = useMemo(() => displayText(text, language), [text, language]);
    const [coloured, setColoured] = useState<{
        text: string;
        tokens: Token[];
    } | null>(null);
    useEffect(() => {
        if (!language || language === "text") return;
        let active = true;
        import("./highlight")
            .then(({ canHighlight, highlight }) => {
                if (!active || !canHighlight(language)) return;
                const tokens = highlight(shown, language);
                startTransition(() => setColoured({ text: shown, tokens }));
            })
            .catch(() => {
                /* The plain text is complete without its colours. */
            });
        return () => {
            active = false;
        };
    }, [shown, language]);
    return (
        <code>
            {coloured?.text === shown ? (
                <Tokens tokens={coloured.tokens} />
            ) : (
                shown
            )}
        </code>
    );
}

export function Tokens({ tokens }: { tokens: readonly Token[] }) {
    return tokens.map((token, index) =>
        typeof token === "string" ? (
            token
        ) : (
            <span key={index} className={"code-" + token[0]}>
                {token[1]}
            </span>
        ),
    );
}

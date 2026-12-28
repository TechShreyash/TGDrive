import { useRef, type KeyboardEvent } from "react";
import { Plus, type LucideIcon } from "lucide-react";
import { MAX_IMPORT_LINKS, type RefusedLink } from "../transfers/importLinks";

const VISIBLE_LINES = 8;

/** One link per line in a field that grows, with a reason for refused lines. */
export function ImportLinksField({
    icon: Icon,
    placeholder,
    hintId,
    text,
    count,
    refused,
    disabled,
    onChange,
    onKeyDown,
}: {
    icon: LucideIcon;
    placeholder: string;
    hintId: string;
    text: string;
    count: number;
    refused: RefusedLink[];
    disabled: boolean;
    onChange: (text: string) => void;
    onKeyDown: (event: KeyboardEvent<HTMLTextAreaElement>) => void;
}) {
    const field = useRef<HTMLTextAreaElement>(null);
    return (
        <>
            <div className="input-with-icon import-links">
                <Icon size={18} aria-hidden="true" />
                <textarea
                    ref={field}
                    id="remote-url"
                    rows={Math.min(text.split("\n").length, VISIBLE_LINES)}
                    wrap="off"
                    required
                    readOnly={disabled}
                    autoComplete="off"
                    autoCapitalize="none"
                    inputMode="url"
                    spellCheck={false}
                    placeholder={placeholder}
                    aria-invalid={refused.length > 0 || undefined}
                    aria-describedby={
                        refused.length ? `${hintId} refused-links` : hintId
                    }
                    value={text}
                    onChange={(event) => onChange(event.target.value)}
                    onKeyDown={onKeyDown}
                />
            </div>
            <div className="import-links-hint">
                <p id={hintId} className="muted">
                    {count > 1
                        ? `${count} links, one import each.`
                        : `One link per line, up to ${MAX_IMPORT_LINKS}.`}
                </p>
                <button
                    type="button"
                    className="text-button"
                    disabled={disabled || !count}
                    onClick={() => {
                        onChange(text.trimEnd() + "\n");
                        field.current?.focus();
                    }}
                >
                    <Plus size={16} aria-hidden="true" /> Add another link
                </button>
            </div>
            {refused.length > 0 && (
                <div id="refused-links" className="refused-links" role="alert">
                    <strong>
                        {refused.length === 1
                            ? "This link was not started:"
                            : `These ${refused.length} links were not started:`}
                    </strong>
                    <ul>
                        {refused.map(({ url, reason }) => (
                            <li key={url}>
                                <span title={url}>{url}</span>
                                {reason}
                            </li>
                        ))}
                    </ul>
                </div>
            )}
        </>
    );
}

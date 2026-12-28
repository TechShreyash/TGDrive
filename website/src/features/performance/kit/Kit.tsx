import { Button } from "@mantine/core";
import {
    ChevronRight,
    CircleCheck,
    Loader,
    TriangleAlert,
    type LucideIcon,
} from "lucide-react";
import { useId, type CSSProperties, type ReactNode } from "react";
import "./kit.css";

/** The four things this page draws. Each keeps its colour everywhere. */
export const COLORS = {
    sent: "var(--pf-sent)",
    received: "var(--pf-received)",
    cpu: "var(--pf-cpu)",
    memory: "var(--pf-memory)",
} as const;

const colored = (color?: string) =>
    (color ? { "--pf-color": color } : undefined) as CSSProperties | undefined;

/** One block of the page. `span` is its share of the twelve columns. */
export function Card({
    title,
    icon: Icon,
    aside,
    span,
    wide,
    children,
    className = "",
}: {
    title: string;
    icon?: LucideIcon;
    /** Links, a state or a control at the end of the heading. */
    aside?: ReactNode;
    span?: number;
    /** Keeps the full width on a medium window. */
    wide?: boolean;
    children: ReactNode;
    className?: string;
}) {
    const id = useId();
    return (
        <section
            className={("pf-card " + className).trim()}
            aria-labelledby={id}
            data-wide={wide || undefined}
            style={
                (span ? { "--pf-span": span } : undefined) as
                    CSSProperties | undefined
            }
        >
            <div className="pf-card-head">
                <h3 id={id}>
                    {Icon && <Icon size={17} aria-hidden="true" />}
                    {title}
                </h3>
                {aside && <div className="pf-card-aside">{aside}</div>}
            </div>
            {children}
        </section>
    );
}

/** A number in large type. Without a reading it says so in plain words. */
export function Value({
    value,
    unit,
    empty = "No reading yet",
}: {
    value: string | null;
    unit?: string;
    empty?: string;
}) {
    return value === null ? (
        <span className="pf-value" data-empty>
            {empty}
        </span>
    ) : (
        <span className="pf-value">
            {value}
            {unit && <small>{unit}</small>}
        </span>
    );
}

/** A headline number, optionally a button that chooses the chart below. */
export function Tile({
    label,
    icon: Icon,
    color,
    value,
    unit,
    empty,
    detail,
    selected,
    onSelect,
    children,
}: {
    label: string;
    icon: LucideIcon;
    color?: string;
    value: string | null;
    unit?: string;
    empty?: string;
    detail?: ReactNode;
    selected?: boolean;
    onSelect?: () => void;
    /** A small line or a meter. */
    children?: ReactNode;
}) {
    const content = (
        <>
            <span className="pf-tile-label">
                <Icon size={16} aria-hidden="true" />
                {label}
            </span>
            <Value value={value} unit={unit} empty={empty} />
            {detail && <span className="pf-tile-detail">{detail}</span>}
            {children}
        </>
    );
    return onSelect ? (
        <button
            type="button"
            className="pf-tile"
            style={colored(color)}
            aria-pressed={selected}
            onClick={onSelect}
        >
            {content}
        </button>
    ) : (
        <div className="pf-tile" style={colored(color)}>
            {content}
        </div>
    );
}

export interface MeterPart {
    label: string;
    value: number;
    color?: string;
    tone?: "warn";
}

/** Parts of a whole on one bar. Values and total share a unit. */
export function Meter({
    label,
    parts,
    total,
}: {
    label: string;
    parts: MeterPart[];
    total: number;
}) {
    const used = parts.reduce((sum, part) => sum + Math.max(0, part.value), 0);
    const share = total > 0 ? Math.min(1, used / total) : 0;
    return (
        <div
            className="pf-meter"
            role="meter"
            aria-label={label}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(share * 100)}
        >
            {total > 0 &&
                parts
                    .filter((part) => part.value > 0)
                    .map((part) => (
                        <span
                            key={part.label}
                            data-tone={part.tone}
                            style={{
                                ...colored(part.color),
                                width:
                                    (part.value / Math.max(total, used)) * 100 +
                                    "%",
                            }}
                        />
                    ))}
        </div>
    );
}

/** Names the colours of a meter or a chart, with their values. */
export function Key({
    items,
}: {
    items: { label: string; value?: string; color?: string }[];
}) {
    return (
        <ul className="pf-key">
            {items.map((item) => (
                <li key={item.label}>
                    <span
                        className="pf-dot"
                        style={colored(item.color)}
                        aria-hidden="true"
                    />
                    {item.label}
                    {item.value !== undefined && <strong>{item.value}</strong>}
                </li>
            ))}
        </ul>
    );
}

export interface Fact {
    label: string;
    value: string;
    detail?: string | null;
}

/** Label and value pairs. Leave out a fact that has nothing to say. */
export function Facts({ facts }: { facts: Fact[] }) {
    return (
        <dl className="pf-facts">
            {facts.map(({ label, value, detail }) => (
                <div key={label}>
                    <dt>{label}</dt>
                    <dd>{value}</dd>
                    {detail && <dd className="pf-fact-detail">{detail}</dd>}
                </div>
            ))}
        </dl>
    );
}

/** A short row of choices of which one is always active. */
export function Segments<T extends string>({
    label,
    value,
    options,
    onChange,
}: {
    label: string;
    value: T;
    options: { value: T; label: string; name: string }[];
    onChange: (value: T) => void;
}) {
    return (
        <div className="pf-segments" role="group" aria-label={label}>
            {options.map((option) => (
                <button
                    key={option.value}
                    type="button"
                    aria-label={option.name}
                    aria-pressed={option.value === value}
                    onClick={() => onChange(option.value)}
                >
                    {option.label}
                </button>
            ))}
        </div>
    );
}

export type Tone = "ok" | "busy" | "warn" | "quiet";

export function Pill({ tone, children }: { tone: Tone; children: ReactNode }) {
    return (
        <span className="pf-pill" data-tone={tone}>
            {children}
        </span>
    );
}

export interface StatusItem {
    id: string;
    tone: Tone;
    title: string;
    detail?: string;
    /** A link when `href` is given, otherwise a button. */
    action?: { label: string; href?: string; onClick?: () => void };
}

const TONE_ICONS: Record<Tone, LucideIcon> = {
    ok: CircleCheck,
    busy: Loader,
    warn: TriangleAlert,
    quiet: Loader,
};

/** What is going on, most important first. The first line is the headline. */
export function StatusBanner({
    label,
    items,
}: {
    label: string;
    items: StatusItem[];
}) {
    return (
        <section className="pf-card pf-status" aria-label={label}>
            {items.map(({ id, tone, title, detail, action }, index) => {
                const Icon = TONE_ICONS[tone];
                const Heading = index ? "h4" : "h3";
                return (
                    <div
                        key={id}
                        className="pf-status-row"
                        data-tone={tone}
                        data-status={id}
                    >
                        <span className="pf-status-icon">
                            <Icon size={19} aria-hidden="true" />
                        </span>
                        <div>
                            <Heading>{title}</Heading>
                            {detail && <p>{detail}</p>}
                        </div>
                        {action &&
                            (action.href ? (
                                <Button
                                    component="a"
                                    variant="default"
                                    href={action.href}
                                >
                                    {action.label}
                                </Button>
                            ) : (
                                <Button
                                    type="button"
                                    variant="default"
                                    onClick={action.onClick}
                                >
                                    {action.label}
                                </Button>
                            ))}
                    </div>
                );
            })}
        </section>
    );
}

/** Details an owner rarely needs, closed until asked for. */
export function More({
    title,
    hint,
    children,
}: {
    title: string;
    hint?: string;
    children: ReactNode;
}) {
    return (
        <details className="pf-more">
            <summary>
                <ChevronRight size={17} aria-hidden="true" />
                {title}
                {hint && <span>{hint}</span>}
            </summary>
            <div className="pf-more-body">{children}</div>
        </details>
    );
}

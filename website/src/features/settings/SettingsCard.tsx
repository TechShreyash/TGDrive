import { Switch } from "@mantine/core";
import type { LucideIcon } from "lucide-react";
import { type ReactNode, useId } from "react";
import SettingHelp from "../../shared/SettingHelp";

/** One group of settings: what it is about on the left, its rows on the right. */
export function SettingsCard({
    id,
    title,
    icon: Icon,
    description,
    help,
    link,
    region = false,
    className = "",
    children,
}: {
    id?: string;
    title: string;
    icon: LucideIcon;
    description?: ReactNode;
    help?: ReactNode;
    link?: ReactNode;
    /** A landmark that assistive technology lists, instead of a group. */
    region?: boolean;
    className?: string;
    children: ReactNode;
}) {
    const heading = useId();
    return (
        <section
            id={id}
            className={("settings-card " + className).trim()}
            role={region ? undefined : "group"}
            aria-labelledby={heading}
        >
            <div className="settings-card-head">
                <div className="settings-label">
                    <Icon size={17} aria-hidden="true" />
                    <h3 id={heading}>{title}</h3>
                    {help && <SettingHelp label={title}>{help}</SettingHelp>}
                </div>
                {description && <p>{description}</p>}
                {link}
            </div>
            <div className="settings-rows">{children}</div>
        </section>
    );
}

/** Label and one line on the left, the control on the right. */
export function SettingRow({
    label,
    labelFor,
    help,
    helpLabel,
    description,
    descriptionId,
    wide = false,
    className = "",
    children,
}: {
    label: string;
    labelFor?: string;
    help?: ReactNode;
    helpLabel?: string;
    description?: ReactNode;
    descriptionId?: string;
    /** For long values that must stay readable, such as an address. */
    wide?: boolean;
    className?: string;
    children?: ReactNode;
}) {
    return (
        <div
            className={("settings-row " + className).trim()}
            data-wide={wide || undefined}
        >
            <div className="settings-row-text">
                <div className="settings-label">
                    {labelFor ? (
                        <label htmlFor={labelFor}>{label}</label>
                    ) : (
                        <strong>{label}</strong>
                    )}
                    {help && (
                        <SettingHelp label={helpLabel ?? label}>
                            {help}
                        </SettingHelp>
                    )}
                </div>
                {description && <p id={descriptionId}>{description}</p>}
            </div>
            {children && <div className="settings-control">{children}</div>}
        </div>
    );
}

export function SettingSwitch({
    label,
    description,
    help,
    helpLabel,
    checked,
    disabled,
    onChange,
}: {
    label: string;
    description?: ReactNode;
    help?: ReactNode;
    helpLabel?: string;
    checked: boolean;
    disabled: boolean;
    onChange: (checked: boolean) => void;
}) {
    const id = useId();
    return (
        <SettingRow
            label={label}
            labelFor={id}
            help={help}
            helpLabel={helpLabel}
            description={description}
            descriptionId={id + "-help"}
            className="settings-row-switch"
        >
            <Switch
                id={id}
                aria-label={label}
                aria-describedby={description ? id + "-help" : undefined}
                onLabel="ON"
                offLabel="OFF"
                checked={checked}
                disabled={disabled}
                onChange={(event) => onChange(event.currentTarget.checked)}
            />
        </SettingRow>
    );
}

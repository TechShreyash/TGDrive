import { dateTimeInputToISO } from "../../shared/types";
import { useTimezone } from "../../shared/useTimezone";

export const EXPIRY_CHOICES = ["1", "7", "30", "never", "custom"] as const;
export type ExpiryChoice = (typeof EXPIRY_CHOICES)[number];
export interface LinkExpiry {
    choice: ExpiryChoice;
    custom: string;
}

const LABELS: Record<ExpiryChoice, string> = {
    "1": "1 day",
    "7": "7 days",
    "30": "30 days",
    never: "Never",
    custom: "Custom",
};

/** The two expiry fields every route that creates a link accepts. */
export function expiryFields({ choice, custom }: LinkExpiry) {
    return {
        expires_in_days:
            choice === "never" || choice === "custom" ? null : Number(choice),
        expires_at:
            choice === "custom" ? dateTimeInputToISO(custom) : undefined,
    };
}

export default function LinkExpiryField({
    value,
    onChange,
    available = EXPIRY_CHOICES,
    legend = "Link expiry",
    autoFocus = false,
}: {
    value: LinkExpiry;
    onChange: (value: LinkExpiry) => void;
    available?: readonly ExpiryChoice[];
    legend?: string;
    autoFocus?: boolean;
}) {
    const { timezone, ready } = useTimezone();
    return (
        <>
            <fieldset className="share-expiry-options">
                <legend>{legend}</legend>
                <div>
                    {EXPIRY_CHOICES.map((choice) => (
                        <button
                            type="button"
                            key={choice}
                            autoFocus={autoFocus && value.choice === choice}
                            disabled={!available.includes(choice)}
                            aria-pressed={value.choice === choice}
                            onClick={() => onChange({ ...value, choice })}
                        >
                            {LABELS[choice]}
                        </button>
                    ))}
                </div>
            </fieldset>
            {value.choice === "custom" && (
                <>
                    <label htmlFor="share-custom-expiry">
                        Expiry date and time ({timezone})
                    </label>
                    <input
                        id="share-custom-expiry"
                        type="datetime-local"
                        required
                        value={value.custom}
                        disabled={!ready}
                        aria-describedby={
                            ready ? undefined : "share-expiry-wait"
                        }
                        onChange={(event) =>
                            onChange({ ...value, custom: event.target.value })
                        }
                    />
                    {!ready && (
                        <p id="share-expiry-wait" className="muted">
                            Waiting for the drive’s timezone…
                        </p>
                    )}
                </>
            )}
        </>
    );
}

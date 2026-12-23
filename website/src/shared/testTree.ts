import {
    Children,
    isValidElement,
    type ReactElement,
    type ReactNode,
} from "react";

type ButtonProps = {
    children?: ReactNode;
    "aria-label"?: string;
    onClick?: () => void;
};

export function findButton(
    node: ReactNode,
    label: string,
): ReactElement<ButtonProps> | undefined {
    for (const child of Children.toArray(node)) {
        if (!isValidElement<ButtonProps>(child)) continue;
        if (child.type === "button" && child.props["aria-label"] === label)
            return child;
        const nested = findButton(child.props.children, label);
        if (nested) return nested;
    }
}

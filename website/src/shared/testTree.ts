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
        const name = child.props["aria-label"] ?? child.props.children;
        if (child.type === "button" && name === label) return child;
        const nested = findButton(child.props.children, label);
        if (nested) return nested;
    }
}

import type { ReactNode } from "react";

export default function PreviewFeedback({
    title,
    action,
    children,
}: {
    title: ReactNode;
    action?: ReactNode;
    children: ReactNode;
}) {
    return (
        <div className="preview-feedback">
            <div className="preview-feedback-header">
                <h3>{title}</h3>
                {action}
            </div>
            {children}
        </div>
    );
}

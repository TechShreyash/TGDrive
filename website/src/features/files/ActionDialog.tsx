import Preview from "../previews/Preview";
import type { ReaderProgressMode } from "../previews/ReaderProgress";
import type { DriveItem } from "../../shared/types";
import "./ActionDialog.css";
import ArchiveDialog, { type ArchiveDialogState } from "./ArchiveDialog";
import {
    DeleteConfirmDialog,
    RestoreConfirmDialog,
    TrashConfirmDialog,
} from "./ConfirmItemDialogs";
import DownloadLinkDialog from "./DownloadLinkDialog";
import ItemNameDialog from "./ItemNameDialog";
import MoveDialog from "./MoveDialog";
import PdfPasswordDialog from "./PdfPasswordDialog";
import PreloadDialog from "./PreloadDialog";
import RemoteImportDialog from "./RemoteImportDialog";
import ShareDialog from "./ShareDialog";

export type ActionDialogState =
    | ArchiveDialogState
    | { type: "pdf-password"; item: DriveItem }
    | { type: "folder" }
    | { type: "rename"; item: DriveItem }
    | { type: "url" }
    | { type: "torrent" }
    | { type: "share"; item: DriveItem }
    | { type: "move"; items: DriveItem[] }
    | { type: "delete"; items: DriveItem[] }
    | { type: "restore"; items: DriveItem[] }
    | { type: "trash"; items: DriveItem[]; links: number }
    | { type: "preview"; item: DriveItem }
    | { type: "download-link"; item: DriveItem }
    | { type: "prepare"; item: DriveItem };

export default function ActionDialog({
    dialog,
    destination,
    destinationName = "My Files",
    auth,
    progressMode,
    onClose,
    onChanged,
    onMoveComplete,
    onNotice,
    onDelete,
    onRestore,
    onTrash,
}: {
    dialog: ActionDialogState;
    destination: string;
    destinationName?: string;
    auth: string;
    progressMode?: ReaderProgressMode;
    onClose: () => void;
    onChanged: () => void;
    onMoveComplete?: (skipped: string[]) => void;
    onNotice: (message: string, error?: boolean) => void;
    onDelete: (items: DriveItem[]) => void;
    onRestore: (items: DriveItem[]) => Promise<void>;
    onTrash: (items: DriveItem[]) => Promise<void>;
}) {
    if (dialog.type === "pdf-password")
        return (
            <PdfPasswordDialog
                item={dialog.item}
                onNotice={onNotice}
                onClose={onClose}
            />
        );
    if (dialog.type === "archive" || dialog.type === "extract")
        return (
            <ArchiveDialog
                dialog={dialog}
                destination={destination}
                onClose={onClose}
                onNotice={onNotice}
            />
        );
    if (dialog.type === "prepare")
        return (
            <PreloadDialog
                item={dialog.item}
                onClose={onClose}
                onNotice={onNotice}
            />
        );
    if (dialog.type === "download-link")
        return (
            <DownloadLinkDialog
                item={dialog.item}
                onClose={onClose}
                onChanged={onChanged}
                onNotice={onNotice}
            />
        );
    if (dialog.type === "move")
        return (
            <MoveDialog
                items={dialog.items}
                onClose={onClose}
                onChanged={onChanged}
                onMoveComplete={onMoveComplete}
            />
        );
    if (dialog.type === "preview")
        return (
            <Preview
                item={dialog.item}
                auth={auth}
                progressMode={progressMode}
                onClose={onClose}
            />
        );
    if (dialog.type === "restore")
        return (
            <RestoreConfirmDialog
                items={dialog.items}
                onClose={onClose}
                onChanged={onChanged}
                onRestore={onRestore}
            />
        );
    if (dialog.type === "trash")
        return (
            <TrashConfirmDialog
                items={dialog.items}
                links={dialog.links}
                onClose={onClose}
                onChanged={onChanged}
                onTrash={onTrash}
            />
        );
    if (dialog.type === "delete")
        return (
            <DeleteConfirmDialog
                items={dialog.items}
                onClose={onClose}
                onDelete={onDelete}
            />
        );
    if (dialog.type === "share")
        return (
            <ShareDialog
                item={dialog.item}
                onClose={onClose}
                onNotice={onNotice}
            />
        );
    if (dialog.type === "folder" || dialog.type === "rename")
        return (
            <ItemNameDialog
                type={dialog.type}
                item={dialog.type === "rename" ? dialog.item : undefined}
                destination={destination}
                destinationName={destinationName}
                onClose={onClose}
                onChanged={onChanged}
                onNotice={onNotice}
            />
        );
    return (
        <RemoteImportDialog
            type={dialog.type}
            destination={destination}
            destinationName={destinationName}
            onClose={onClose}
            onNotice={onNotice}
        />
    );
}

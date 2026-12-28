import { HardDriveDownload } from "lucide-react";
import { ErrorNotice, Modal, Spinner } from "../../shared/components";
import { itemPath, type DriveItem } from "../../shared/types";
import { performanceApi } from "../performance/performanceApi";
import { useDialogAction } from "./useDialogAction";

export default function PreloadDialog({
    item,
    onClose,
    onNotice,
}: {
    item: DriveItem;
    onClose: () => void;
    onNotice: (message: string, error?: boolean) => void;
}) {
    const { busy, error, close, run } = useDialogAction(onClose);
    return (
        <Modal
            title="Preload file"
            icon={<HardDriveDownload />}
            tone="blue"
            description={item.name}
            onClose={close}
        >
            <p>
                Cache the whole file on the server for faster later streaming
                and downloads. This uses the shared cache budget and runs behind
                active streams and downloads. Cached bytes may be removed when
                space is needed.
            </p>
            <p>
                Opening or streaming fetches requested chunks with adaptive,
                bounded read-ahead. Automatic preloading can warm additional
                upcoming playback chunks. Downloads fetch their requested
                ranges. Use this action to preload the entire file in advance.
                Your device still needs an internet connection to access the
                server copy.
            </p>
            <p>
                View progress and manage cached files in{" "}
                <a className="inline-link" href="/?view=preloads">
                    Preloads
                </a>
                .
            </p>
            <ErrorNotice message={error} />
            <div className="dialog-actions">
                <button
                    className="secondary-button"
                    onClick={close}
                    disabled={busy}
                >
                    Close
                </button>
                <button
                    className="primary-button"
                    disabled={busy}
                    onClick={() =>
                        void run(async () => {
                            const job = await performanceApi.prepare(
                                itemPath(item),
                            );
                            onNotice(
                                job.state === "ready"
                                    ? "File is already fully cached on the server. View it in Preloads."
                                    : job.state === "preparing"
                                      ? "File is preloading on the server. View progress in Preloads."
                                      : "Preload queued. View progress in Preloads.",
                            );
                            onClose();
                        })
                    }
                >
                    {busy ? <Spinner /> : null}
                    Preload file
                </button>
            </div>
        </Modal>
    );
}

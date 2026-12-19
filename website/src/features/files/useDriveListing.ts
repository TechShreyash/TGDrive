import { useEffect, useMemo, useRef, useSyncExternalStore } from "react";
import {
    createDriveListing,
    type DriveListingCallbacks,
    type DriveListingQuery,
} from "./driveListing";

export function useDriveListing(
    query: DriveListingQuery,
    callbacks: DriveListingCallbacks,
) {
    const callbacksRef = useRef(callbacks);
    callbacksRef.current = callbacks;

    const controller = useMemo(
        () =>
            createDriveListing(undefined, {
                onShareAuthFailure: (auth, kind, message) =>
                    callbacksRef.current.onShareAuthFailure?.(
                        auth,
                        kind,
                        message,
                    ),
                onBackgroundRetryNotice: (message) =>
                    callbacksRef.current.onBackgroundRetryNotice?.(message),
                onPageSelected: (page) =>
                    callbacksRef.current.onPageSelected?.(page),
                onSearchOffsetReset: () =>
                    callbacksRef.current.onSearchOffsetReset?.(),
            }),
        [],
    );

    const snapshot = useSyncExternalStore(
        controller.subscribe,
        controller.getSnapshot,
        controller.getSnapshot,
    );

    useEffect(() => {
        controller.syncQuery(query);
    }, [
        controller,
        query.view,
        query.path,
        query.auth,
        query.authenticated,
        query.recoveryOnly,
        query.publicShareLocked,
        query.folderSort,
        query.folderOrder,
        query.markedSort,
        query.markedOrder,
        query.searchSort,
        query.searchOrder,
        query.searchOffset,
        query.scopedQuery,
        query.folderFilter,
        query.savedPage,
        query.positionKey,
        query.highlightId,
        query.historicalItem,
    ]);

    useEffect(() => () => controller.dispose(), [controller]);

    return { controller, snapshot };
}

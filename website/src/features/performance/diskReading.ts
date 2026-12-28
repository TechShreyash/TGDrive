import type { PerformanceSnapshot } from "./performanceApi";
import { measuredNumber } from "./performanceReadings";

export interface DiskReading {
    /** Null when the disk did not return a reading. */
    free: number | null;
    total: number | null;
    /** What new files may still use, after the space TGDrive keeps free. */
    headroom: number | null;
    /** The owner named a disk to check, and that check gave no answer. */
    checkFailed: boolean;
}

/** The disk TGDrive writes to. A disk check that the owner configured decides;
 *  without one, which is the usual case, the filesystem reading does. */
export function diskReading(
    snapshot: PerformanceSnapshot | undefined,
    current: boolean,
): DiskReading {
    const none = { free: null, total: null, headroom: null };
    if (!snapshot || !current) return { ...none, checkFailed: false };
    const disk = snapshot.server.disk;
    const capacity = snapshot.resource_summary?.storage.data ?? disk.capacity;
    const total =
        disk.available === false ? null : measuredNumber(disk.total_bytes);
    if (capacity?.backing.configured) {
        if (!capacity.backing.available || !capacity.effective.available)
            return { ...none, checkFailed: true };
        return {
            free: measuredNumber(capacity.effective.free_bytes),
            total: measuredNumber(capacity.effective.total_bytes),
            headroom: measuredNumber(capacity.effective.headroom_bytes),
            checkFailed: false,
        };
    }
    return {
        free: disk.available === false ? null : measuredNumber(disk.free_bytes),
        total,
        headroom: measuredNumber(capacity?.effective.headroom_bytes),
        checkFailed: false,
    };
}

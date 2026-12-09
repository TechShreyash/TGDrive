type Kind = "video" | "pdf";
type Scope = "share" | "demo";
type Owners = [fileId: string, writerId: string][];

let database: Promise<IDBDatabase> | undefined;

function ownershipDatabase() {
    database ??= new Promise<IDBDatabase>((resolve, reject) => {
        const open = indexedDB.open("tgdrive.reader-ownership", 1);
        open.onupgradeneeded = () => open.result.createObjectStore("owners");
        open.onsuccess = () => resolve(open.result);
        open.onerror = () => reject(open.error);
    }).catch((error) => {
        database = undefined;
        throw error;
    });
    return database;
}

function ownerKey(kind: Kind, scope: Scope, fileId: string) {
    return "tgdrive.reader-owner:" + kind + ":" + scope + ":" + fileId;
}

function finalKey(key: string, writer: string) {
    return key + ":" + writer;
}

/** A closing tab stages its bookmark synchronously in its own slot. */
export function readLocalFinalProgress<T>(
    kind: Kind,
    scope: Scope,
    fileId: string,
    validate: (candidate: unknown) => T | null,
): T | null {
    try {
        const key = ownerKey(kind, scope, fileId);
        const writer = localStorage.getItem(key);
        const raw = writer && localStorage.getItem(finalKey(key, writer));
        return raw ? validate(JSON.parse(raw)) : null;
    } catch {
        return null;
    }
}

/** IndexedDB serializes ordinary bookmark writes and ownership across tabs. */
export function createLocalProgressWriter<T>(
    kind: Kind,
    scope: Scope,
    fileId: string,
    validate: (candidate: unknown) => T | null,
    persist: (fileId: string, value: T) => void,
) {
    const scopeKey = kind + ":" + scope;
    const key = ownerKey(kind, scope, fileId);
    const writerId = Array.from(
        crypto.getRandomValues(new Uint32Array(4)),
    ).join("-");
    let pending = Promise.resolve();
    let claim: Promise<void> | undefined;
    let closed = false;
    let sequence = 0;
    let checkpointSequence = 0;

    function checkpoint(value?: T) {
        if (!value || localStorage.getItem(key) !== writerId) return;
        checkpointSequence = ++sequence;
        const slot = finalKey(key, writerId);
        localStorage.setItem(slot, JSON.stringify(value));
        if (localStorage.getItem(key) !== writerId)
            localStorage.removeItem(slot);
    }

    function queue(
        update: (owners: Owners, store: IDBObjectStore) => void,
        after?: Promise<void>,
    ) {
        const next = pending.then(async () => {
            await after;
            const db = await ownershipDatabase();
            await new Promise<void>((resolve, reject) => {
                const transaction = db.transaction("owners", "readwrite");
                const store = transaction.objectStore("owners");
                const read = store.get(scopeKey);
                read.onsuccess = () => {
                    try {
                        update(read.result ?? [], store);
                    } catch (error) {
                        transaction.abort();
                        reject(error);
                    }
                };
                transaction.oncomplete = () => resolve();
                transaction.onabort = () => reject(transaction.error);
            });
        });
        pending = next.catch(() => {});
        return next;
    }

    return {
        async start() {
            if (closed) return;
            claim ??= queue((owners, store) => {
                if (closed) return;
                const previous = localStorage.getItem(key);
                const final = readLocalFinalProgress(
                    kind,
                    scope,
                    fileId,
                    validate,
                );
                if (final) persist(fileId, final);
                localStorage.setItem(key, writerId);
                if (previous) localStorage.removeItem(finalKey(key, previous));

                const recent = owners.filter(([file]) => file !== fileId);
                for (const [file, owner] of recent.slice(
                    0,
                    Math.max(0, recent.length - 199),
                )) {
                    const evicted = ownerKey(kind, scope, file);
                    // Keep the last final bookmark when retiring an idle ownership slot.
                    const saved = readLocalFinalProgress(
                        kind,
                        scope,
                        file,
                        validate,
                    );
                    if (saved) persist(file, saved);
                    localStorage.removeItem(evicted);
                    localStorage.removeItem(finalKey(evicted, owner));
                }
                store.put(
                    [...recent.slice(-199), [fileId, writerId]],
                    scopeKey,
                );
            });
            await claim;
        },
        checkpoint(value?: T) {
            if (!closed) checkpoint(value);
        },
        close(value?: T) {
            if (closed) return;
            closed = true;
            checkpoint(value);
        },
        async save(value: T) {
            if (!claim || closed) return;
            const order = ++sequence;
            await queue(() => {
                if (
                    !closed &&
                    order > checkpointSequence &&
                    localStorage.getItem(key) === writerId
                ) {
                    persist(fileId, value);
                    localStorage.removeItem(finalKey(key, writerId));
                }
            }, claim);
        },
    };
}

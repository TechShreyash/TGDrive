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

/** A read/write transaction serializes claims and localStorage saves across tabs. */
export function createLocalProgressWriter(
    kind: "video" | "pdf",
    scope: Scope,
    fileId: string,
) {
    const key = kind + ":" + scope;
    const writerId = Array.from(
        crypto.getRandomValues(new Uint32Array(4)),
    ).join("-");
    let claim: Promise<void> | undefined;
    let closed = false;
    async function withOwners(
        update: (owners: Owners, store: IDBObjectStore) => void,
    ) {
        const db = await ownershipDatabase();
        await new Promise<void>((resolve, reject) => {
            const transaction = db.transaction("owners", "readwrite");
            const store = transaction.objectStore("owners");
            const read = store.get(key);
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
    }
    return {
        async start() {
            if (closed) return;
            claim ??= withOwners((owners, store) => {
                if (closed) return;
                const recent = owners.filter(([file]) => file !== fileId);
                store.put([...recent.slice(-199), [fileId, writerId]], key);
            });
            await claim;
        },
        close() {
            closed = true;
        },
        async save(write: () => void) {
            if (!claim) return;
            await claim;
            await withOwners((owners) => {
                if (
                    owners.some(
                        ([file, writer]) =>
                            file === fileId && writer === writerId,
                    )
                )
                    write();
            });
        },
    };
}

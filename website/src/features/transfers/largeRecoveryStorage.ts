import type { RecoveryStoragePort, SavedRows } from "./transferPorts";

/**
 * localStorage ends at about 5 million characters for the whole site, which is
 * about 7,000 saved uploads. Further rows go to IndexedDB, so a large folder is
 * saved completely and other saved settings keep their space.
 */
const LOCAL_KEYS = 3000;
const OPEN_MS = 5000;
const DATABASE = "tgdrive-uploads";
const ROWS = "rows";

/** Saved rows by key. Every method rejects when the browser refuses access. */
export interface RowDatabase {
    load(): Promise<[string, string][]>;
    read(key: string): Promise<string | undefined>;
    /** Saves all changes or none. Null removes a row. */
    write(changes: Map<string, string | null>): Promise<void>;
}

function finished<T>(request: IDBRequest<T>): Promise<T> {
    return new Promise((resolve, reject) => {
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error);
    });
}

export class IndexedRows implements RowDatabase {
    private opened: Promise<IDBDatabase> | undefined;

    private open(): Promise<IDBDatabase> {
        if (this.opened) return this.opened;
        const forget = () => {
            this.opened = undefined;
        };
        this.opened = new Promise<IDBDatabase>((resolve, reject) => {
            const request = indexedDB.open(DATABASE, 1);
            // Some browsers never answer, for example with a damaged profile.
            const timer = setTimeout(
                () => reject(new Error("The browser database did not open.")),
                OPEN_MS,
            );
            request.onupgradeneeded = () =>
                request.result.createObjectStore(ROWS);
            request.onerror = () => {
                clearTimeout(timer);
                reject(request.error);
            };
            request.onsuccess = () => {
                clearTimeout(timer);
                const database = request.result;
                database.onclose = forget;
                database.onversionchange = () => {
                    database.close();
                    forget();
                };
                resolve(database);
            };
        });
        this.opened.catch(forget);
        return this.opened;
    }

    async load() {
        const rows = (await this.open()).transaction(ROWS).objectStore(ROWS);
        const [keys, values] = await Promise.all([
            finished(rows.getAllKeys()),
            finished(rows.getAll()),
        ]);
        return keys.map((key, index): [string, string] => [
            String(key),
            String(values[index]),
        ]);
    }

    async read(key: string) {
        const rows = (await this.open()).transaction(ROWS).objectStore(ROWS);
        return finished<string | undefined>(rows.get(key));
    }

    async write(changes: Map<string, string | null>) {
        const transaction = (await this.open()).transaction(ROWS, "readwrite");
        const rows = transaction.objectStore(ROWS);
        for (const [key, value] of changes)
            if (value === null) rows.delete(key);
            else rows.put(value, key);
        await new Promise<void>((resolve, reject) => {
            transaction.oncomplete = () => resolve();
            transaction.onerror = transaction.onabort = () =>
                reject(transaction.error);
        });
    }
}

/**
 * localStorage first, and IndexedDB for the rows that do not fit there. Those rows
 * are also kept in memory, because reads must answer at once. Other tabs learn
 * about them through a channel, as they do from storage events for the first ones.
 */
export class LargeRecoveryStorage implements RecoveryStoragePort {
    private readonly rows = new Map<string, string>();
    private keys: string[] | undefined;
    private unsaved = new Map<string, string | null>();
    private writing = new Map<string, string | null>();
    /** Rows being read again, until this tab changes them itself. */
    private readonly reading = new Set<string>();
    private saving: Promise<void> = Promise.resolve();
    private saveQueued = false;
    private failure: unknown;
    private unavailable = false;
    private loaded: Promise<void> | undefined;
    private channel: BroadcastChannel | undefined;
    private listener: ((changes: SavedRows) => void) | undefined;
    private readonly local: RecoveryStoragePort;
    private readonly database: RowDatabase;
    private readonly prefix: string;
    private readonly localKeys: number;

    constructor(
        local: RecoveryStoragePort,
        database: RowDatabase,
        prefix: string,
        localKeys = LOCAL_KEYS,
    ) {
        this.local = local;
        this.database = database;
        this.prefix = prefix;
        this.localKeys = localKeys;
    }

    get length() {
        return this.local.length + this.rows.size;
    }

    key(index: number) {
        const { length } = this.local;
        if (index < length) return this.local.key(index);
        this.keys ??= [...this.rows.keys()];
        return this.keys[index - length] ?? null;
    }

    getItem(key: string) {
        return this.local.getItem(key) ?? this.rows.get(key) ?? null;
    }

    setItem(key: string, value: string) {
        if (
            this.unavailable ||
            !key.startsWith(this.prefix) ||
            (!this.rows.has(key) &&
                (this.local.length < this.localKeys ||
                    this.local.getItem(key) !== null))
        ) {
            this.local.setItem(key, value);
            return;
        }
        this.change(key, value);
        // The row stays in memory and is tried again with the next change.
        if (this.failure) throw this.failure;
    }

    removeItem(key: string) {
        if (this.rows.has(key) && !this.unavailable) this.change(key, null);
        else this.local.removeItem(key);
    }

    /** Reads the rows of an earlier visit, and follows those of other tabs. */
    load(changed: (changes: SavedRows) => void): Promise<void> {
        this.listener = changed;
        this.connect();
        this.loaded ??= this.database.load().then(
            (rows) => {
                for (const [key, value] of rows)
                    if (!this.isChanging(key)) this.show(key, value);
            },
            () => this.useLocalOnly(),
        );
        return this.loaded;
    }

    /** Reads what the previous holder of this row's lock has saved. */
    async refresh(key: string) {
        if (this.unavailable || this.local.getItem(key) !== null) return;
        this.reading.add(key);
        try {
            await this.saved();
            const value = await this.database.read(key);
            if (this.reading.has(key) && !this.isChanging(key))
                this.show(key, value ?? null);
        } catch {
            /* The copy in memory is the best answer now. */
        } finally {
            this.reading.delete(key);
        }
    }

    /** Ends when all changes so far are saved, or could not be saved. */
    async saved() {
        if (this.saveQueued) await Promise.resolve();
        await this.saving;
    }

    private show(key: string, value: string | null) {
        if (value === null) this.rows.delete(key);
        else this.rows.set(key, value);
        this.keys = undefined;
    }

    private isChanging(key: string) {
        return this.unsaved.has(key) || this.writing.has(key);
    }

    /** Without the database, saved rows end where localStorage ends. */
    private useLocalOnly() {
        this.unavailable = true;
        for (const [key, value] of this.rows)
            try {
                this.local.setItem(key, value);
                this.show(key, null);
            } catch {
                return; // The next change of a row reports this.
            }
    }

    private change(key: string, value: string | null) {
        this.reading.delete(key);
        this.show(key, value);
        this.unsaved.set(key, value);
        if (this.saveQueued) return;
        this.saveQueued = true;
        // Rows that change together are saved together.
        queueMicrotask(() => {
            this.saveQueued = false;
            this.saving = this.saving.then(() => this.save());
        });
    }

    private async save() {
        const changes = this.unsaved;
        if (!changes.size || this.unavailable) return;
        this.unsaved = new Map();
        this.writing = changes;
        try {
            await this.database.write(changes);
            this.failure = undefined;
            this.connect()?.postMessage([...changes]);
        } catch (error) {
            this.failure = error;
            for (const [key, value] of changes)
                if (!this.unsaved.has(key)) this.unsaved.set(key, value);
        } finally {
            this.writing = new Map();
        }
    }

    private connect() {
        if (this.channel || !globalThis.BroadcastChannel) return this.channel;
        this.channel = new BroadcastChannel(DATABASE);
        this.channel.onmessage = ({ data }: MessageEvent<SavedRows>) => {
            const changes = data.filter(([key]) => !this.isChanging(key));
            for (const [key, value] of changes) this.show(key, value);
            this.listener?.(changes);
        };
        return this.channel;
    }
}

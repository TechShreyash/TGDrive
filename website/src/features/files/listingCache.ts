/** The most recently used entries, dropping the oldest beyond `limit`. */
export function createListingCache<T>(limit: number) {
    const entries = new Map<string, T>();
    return {
        has: (key: string) => entries.has(key),
        set(key: string, value: T) {
            entries.delete(key);
            entries.set(key, value);
            if (entries.size > limit)
                entries.delete(entries.keys().next().value!);
        },
        /** Remove and return an entry, for the listing that becomes active. */
        take(key: string): T | undefined {
            const value = entries.get(key);
            entries.delete(key);
            return value;
        },
        clear: () => entries.clear(),
    };
}

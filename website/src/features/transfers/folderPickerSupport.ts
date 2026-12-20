const folderPickerSupport = new WeakMap<object, boolean>();

/** Detect webkitdirectory once per document instead of creating inputs per render. */
export function isFolderPickerSupported(): boolean {
    if (typeof document === "undefined") return false;
    const cached = folderPickerSupport.get(document);
    if (cached !== undefined) return cached;
    const supported = "webkitdirectory" in document.createElement("input");
    folderPickerSupport.set(document, supported);
    return supported;
}

/**
 * Copies text that may still be on its way from the server. Safari only allows
 * a write that starts during the click, so pending text is handed over at once.
 *
 * Resolves to false when the browser refuses, so the caller can show the text.
 * Rejects when the text itself could not be loaded.
 */
export async function copyText(
    text: string | Promise<string>,
): Promise<boolean> {
    const written =
        typeof text === "string"
            ? Promise.resolve(false)
            : writePending(text).then(
                  () => true,
                  () => false,
              );
    const value = await text;
    if (await written) return true;
    try {
        await navigator.clipboard.writeText(value);
        return true;
    } catch {
        return false;
    }
}

async function writePending(text: Promise<string>) {
    const blob = text.then(
        (value) => new Blob([value], { type: "text/plain" }),
    );
    // Browsers that never read the blob must not report its failure as unhandled.
    blob.catch(() => {});
    await navigator.clipboard.write([
        new ClipboardItem({ "text/plain": blob }),
    ]);
}

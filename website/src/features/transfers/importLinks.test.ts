import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { Job, LinkImportResult } from "../../shared/types";
import {
    importLinkName,
    importLinkProblem,
    ImportSubmissions,
    readImportLinks,
    type ImportLink,
} from "./importLinks";
import { createMemoryStorage } from "./transferTestHarness";
import { createTestTransferApi } from "./transferTestLocks";
import { TransferManager } from "./transfers";
import { summarizeBatches } from "./transferBatches";

const magnet = "magnet:?xt=urn:btih:" + "a".repeat(40);
const files = "https://files.example/";
const options = {
    kind: "remote" as const,
    destination: "/",
    singleThreaded: false,
};

beforeEach(() => {
    vi.stubGlobal("localStorage", createMemoryStorage());
    vi.stubGlobal("window", new EventTarget());
});
afterEach(() => {
    vi.unstubAllGlobals();
});

function accepted(links: ImportLink[]): LinkImportResult[] {
    return links.map(({ url, client_request_id }) => ({
        client_request_id,
        status: 200,
        id: "job-" + url,
        data: {
            id: "job-" + url,
            kind: "remote",
            name: importLinkName(url, "remote"),
            status: "queued",
            phase: "checking_source",
            current: 0,
            total: 0,
        } satisfies Job,
    }));
}

it("reads one link per line and drops blanks and exact duplicates", () => {
    const pasted = `\n ${files}a b.zip \r\n\n${files}c ${magnet}&dn=x\n${files}c\n`;
    expect(readImportLinks(pasted)).toEqual([
        files + "a b.zip",
        files + "c",
        magnet + "&dn=x",
    ]);
    expect(readImportLinks(" \n ")).toEqual([]);
});

it("says which dialog takes a link of the other kind", () => {
    expect(importLinkProblem(files + "a.torrent", "remote")).toBe("");
    expect(importLinkProblem(magnet, "remote")).toContain("Use Import torrent");
    expect(importLinkProblem("notes", "remote")).toContain("HTTP or HTTPS");
    expect(importLinkProblem("https://me:secret@files.example/a", "remote"))
        // A sign-in inside a link is never sent.
        .toContain("HTTP or HTTPS");
    expect(importLinkProblem(magnet, "torrent")).toBe("");
    expect(importLinkProblem(files + "download?id=7", "torrent")).toBe("");
    expect(importLinkProblem(files + "movie.MKV", "torrent")).toContain(
        "Use Upload from URL",
    );
    expect(importLinkProblem("magnet:?dn=nothing", "torrent")).toContain(
        "magnet link",
    );
});

it("starts usable links and gives a reason for each refused line", async () => {
    const send = vi.fn(async (_kind: string, links: ImportLink[]) => ({
        results: accepted(links).map((result, index) =>
            index === 1
                ? {
                      client_request_id: result.client_request_id,
                      status: 429,
                      error: "There are too many active transfers.",
                  }
                : result,
        ),
    }));
    const manager = new TransferManager({
        api: createTestTransferApi({ importLinks: send }),
    });
    const left = await new ImportSubmissions().start(
        [files + "a.bin", magnet, files + "b.bin", files + "c.bin"],
        options,
        (...args) => manager.startLinks(...args),
    );
    expect(send).toHaveBeenCalledOnce();
    expect(left).toEqual([
        { url: magnet, reason: expect.stringContaining("Import torrent") },
        {
            url: files + "b.bin",
            reason: "There are too many active transfers.",
        },
    ]);
    // Separate rows, in the order of the lines, and never as a folder.
    const rows = manager.snapshot();
    expect(rows.map((row) => row.name)).toEqual(["a.bin", "c.bin"]);
    expect(new Set(rows.map((row) => row.batchId)).size).toBe(2);
    expect(rows.every((row) => !row.folderUpload && row.jobId)).toBe(true);
    expect(
        summarizeBatches(rows.toReversed(), Date.now()).map(({ name }) => name),
    ).toEqual(["a.bin", "c.bin"]);
});

it("sends the same request IDs again after a lost answer", async () => {
    const requests: string[][] = [];
    let online = false;
    const start = async (_kind: string, links: ImportLink[]) => {
        requests.push(links.map((link) => link.client_request_id));
        if (!online) throw new Error("Could not reach the server.");
        return [];
    };
    const submissions = new ImportSubmissions();
    const links = [files + "a", files + "b"];
    await expect(submissions.start(links, options, start)).rejects.toThrow(
        "Could not reach the server.",
    );
    online = true;
    await submissions.start([...links, files + "c"], options, start);
    expect(requests[1]?.slice(0, 2)).toEqual(requests[0]);
    // Once accepted, the same link is a new import on purpose.
    await submissions.start(links, options, start);
    expect(requests[2]).not.toEqual(requests[0]);
});

it("keeps an unanswered link's ID when it is sent alone", async () => {
    const submissions = new ImportSubmissions();
    let id = "";
    await submissions
        .start([files + "a", files + "b"], options, async (_kind, links) => {
            id = links[1]?.client_request_id ?? "";
            throw new Error("Could not reach the server.");
        })
        .catch(() => {});
    const other = { ...options, singleThreaded: true };
    expect(submissions.take(files + "b", other)).not.toBe(id);
    expect(submissions.take(files + "b", options, "name")).not.toBe(id);
    expect(submissions.take(files + "b", options)).toBe(id);
    // A single import owns its ID, so the next one is new on purpose.
    expect(submissions.take(files + "b", options)).not.toBe(id);
});

it("sends nothing when there are more than 100 links", async () => {
    const start = vi.fn();
    const links = Array.from({ length: 101 }, (_, index) => files + index);
    await expect(
        new ImportSubmissions().start(links, options, start),
    ).rejects.toThrow("You have 101.");
    expect(start).not.toHaveBeenCalled();
});

it("does not repeat a row that polling found first", async () => {
    const manager = new TransferManager({
        api: createTestTransferApi({
            importLinks: async (_kind, links) => {
                manager.addJob("job-" + files + "a", "a", "/", "remote");
                return { results: accepted(links) };
            },
        }),
    });
    await manager.startLinks(
        "remote",
        [{ url: files + "a", client_request_id: "a".repeat(16) }],
        "/",
        false,
    );
    expect(manager.snapshot()).toHaveLength(1);
});

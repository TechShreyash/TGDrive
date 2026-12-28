import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, type AppPassword } from "../../shared/api";
import {
    AppPasswordList,
    CopyField,
    passwordDetails,
    webDavAddress,
} from "./WebDavSettings";

const laptop: AppPassword = {
    id: "a1",
    name: "Laptop",
    read_only: false,
    created_at: 1_790_000_000,
    last_used_at: null,
};

beforeEach(() => vi.stubGlobal("window", new EventTarget()));
afterEach(() => vi.unstubAllGlobals());

describe("WebDAV settings", () => {
    it("shows the address of this website", () => {
        expect(webDavAddress("https://drive.example")).toBe(
            "https://drive.example/dav/",
        );
    });

    it("tells what a password may do and whether it is used", () => {
        expect(passwordDetails(laptop)).toMatch(
            /^Read and change · Created .*2026 · Never used$/,
        );
        expect(
            passwordDetails({
                ...laptop,
                read_only: true,
                last_used_at: 1_790_086_400,
            }),
        ).toMatch(/^Read-only · Created .* · Last used .*2026/);
    });

    it("names the password that a button revokes", () => {
        const list = renderToStaticMarkup(
            <AppPasswordList
                passwords={[laptop]}
                disabled={false}
                onRevoke={() => {}}
            />,
        );
        expect(list).toContain('aria-label="Revoke Laptop"');
        const empty = renderToStaticMarkup(
            <AppPasswordList
                passwords={[]}
                disabled={false}
                onRevoke={() => {}}
            />,
        );
        expect(empty).toContain("No app passwords yet.");
        expect(empty).toContain("Your website password does not work here.");
    });

    it("labels each value that can be copied", () => {
        const field = renderToStaticMarkup(
            <CopyField label="App password" value="secret" />,
        );
        const id = /<label for="([^"]+)">App password<\/label>/.exec(field);
        expect(field).toContain(`id="${id?.[1]}"`);
        expect(field).toContain('aria-label="Copy app password"');
    });

    it("sends only what the owner chose", async () => {
        const fetcher = vi.fn(async () => Response.json({ passwords: [] }));
        vi.stubGlobal("fetch", fetcher);
        await api.saveWebDavSettings(true);
        await api.createAppPassword("Laptop", true);
        await api.revokeAppPassword("a/1");
        const calls = fetcher.mock.calls as unknown as [string, RequestInit][];
        expect(
            calls.map(([url, options]) => [options.method, url, options.body]),
        ).toEqual([
            ["PATCH", "/api/v1/settings/webdav", '{"enabled":true}'],
            [
                "POST",
                "/api/v1/settings/webdav/passwords",
                '{"name":"Laptop","read_only":true}',
            ],
            ["DELETE", "/api/v1/settings/webdav/passwords/a%2F1", undefined],
        ]);
    });
});

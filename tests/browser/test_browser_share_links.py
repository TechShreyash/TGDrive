"""Independent-link workflows on the real production bundle."""

from __future__ import annotations

import os
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest

if os.environ.get("TGDRIVE_E2E") != "1":
    pytest.skip("Set TGDRIVE_E2E=1 for Chromium checks", allow_module_level=True)

from tests.support import browser_fixtures as fixtures
from tests.support.book_samples import epub
from tests.support.browser_fixtures import ARTIFACTS, CONTROL, expect, login

browser, desktop, server = fixtures.browser, fixtures.desktop, fixtures.server
pytestmark = pytest.mark.e2e


def test_grid_folder_headers_keep_native_list_semantics(server, desktop):
    _, page = desktop
    login(page, server.url)
    page.request.post(server.url + "/__test__/books", headers=CONTROL)
    page.goto(server.url)
    page.get_by_role("button", name="Grid view", exact=True).click()
    file_list = page.get_by_role("region", name="File list", exact=True)
    expect(file_list).to_be_visible()
    header = file_list.get_by_role("listitem").filter(
        has=page.get_by_role("heading", name="Folders", exact=True)
    )
    expect(header).to_have_count(1)


def test_independent_share_ui_and_public_download_revocation(server, desktop, browser):
    context, page = desktop
    context.grant_permissions(["clipboard-read", "clipboard-write"], origin=server.url)
    login(page, server.url)
    folder = page.request.post(server.url + "/__test__/books", headers=CONTROL).json()[
        "path"
    ]
    first = page.request.post(
        server.url + "/api/v1/shares",
        data={"path": folder, "label": "Alex", "expires_in_days": 1},
    ).json()
    second = page.request.post(
        server.url + "/api/v1/shares",
        data={"path": folder, "label": "Book club", "expires_in_days": 30},
    ).json()
    page.get_by_role("link", name="Shared Links", exact=True).click()
    expect(page.locator(".share-row")).to_have_count(2)
    expect(page.get_by_text("Unnamed link", exact=False)).to_have_count(0)
    expect(page.get_by_role("button", name="New Link", exact=True)).to_have_count(0)
    for share, label in [(first, "Alex"), (second, "Book club")]:
        row = page.locator(".share-row").filter(has_text=label)
        copy = row.locator(".share-copy")
        expect(copy).to_have_text("Copy")
        copy.click()
        expect(copy).to_have_attribute(
            "aria-label", __import__("re").compile("^Link copied")
        )
        copied_url = page.evaluate("navigator.clipboard.readText()")
        assert share["auth"] in copied_url and folder.strip("/") in copied_url
    assert len(page.request.get(server.url + "/api/v1/shares").json()["shares"]) == 2
    page.get_by_role("button", name="Edit link Alex", exact=True).click()
    page.get_by_label("Link label", exact=True).fill("Alex review")
    page.get_by_label("No expiry", exact=True).check()
    page.get_by_role("button", name="Save changes", exact=True).click()
    expect(
        page.get_by_role("button", name="Edit link Alex review", exact=True)
    ).to_be_visible()
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    for width, theme in [(1440, "light"), (390, "dark"), (320, "light")]:
        page.set_viewport_size({"width": width, "height": 900 if width > 700 else 844})
        page.evaluate(
            """theme => {
          localStorage.setItem('tgdrive.appearance', theme);
          window.dispatchEvent(new CustomEvent(
            'tgdrive:appearance-changed', {detail: theme}
          ));
        }""",
            theme,
        )
        expect(page.locator("html")).to_have_attribute("data-theme", theme)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(path=ARTIFACTS / f"independent-links-{theme}-{width}.png")
    page.set_viewport_size({"width": 1440, "height": 900})
    copied = page.request.post(
        server.url + "/api/v1/shares/link", data={"share_id": first["id"]}
    ).json()
    assert copied["auth"] == first["auth"]
    public = browser.new_context(viewport={"width": 390, "height": 844})
    try:
        reader = public.new_page()
        reader.goto(
            server.url + "/?path=/share_" + folder.strip("/") + "&auth=" + first["auth"]
        )
        reader.get_by_role("button", name="The little journey.epub", exact=True).press(
            "Enter"
        )
        download = reader.get_by_role("link", name="Download Original", exact=True)
        with reader.expect_download() as result:
            download.click()
        assert result.value.path().read_bytes() == epub(unsafe=True)
        row = page.locator(".share-row").filter(has_text="Alex review")
        row.get_by_role(
            "button", name="Revoke Link for Reading samples", exact=True
        ).click()
        page.get_by_role("button", name="Revoke Link", exact=True).click()
        expect(page.locator(".share-row")).to_have_count(1)
        reader.reload()
        expect(reader.get_by_text("This link has expired", exact=False)).to_be_visible()
        reader.goto(
            server.url
            + "/?path=/share_"
            + folder.strip("/")
            + "&auth="
            + second["auth"]
        )
        reader.get_by_role("button", name="The little journey.epub", exact=True).press(
            "Enter"
        )
        expect(download).to_be_visible()
        assert (
            page.request.post(
                server.url + "/api/getDirectory",
                data={"path": "/share_" + folder.strip("/"), "auth": first["auth"]},
            ).status
            == 403
        )
        assert (
            page.request.post(
                server.url + "/api/getDirectory",
                data={"path": "/share_" + folder.strip("/"), "auth": second["auth"]},
            ).status
            == 200
        )
    finally:
        public.close()


@pytest.mark.parametrize(
    "zone,browser_zone,expected,edited",
    [
        ("UTC", "Asia/Kolkata", "2030-01-15T18:00:00.000Z", "2030-01-16T19:15:00.000Z"),
        ("Asia/Kolkata", "UTC", "2030-01-15T12:30:00.000Z", "2030-01-16T13:45:00.000Z"),
        (
            "America/New_York",
            "UTC",
            "2030-01-15T23:00:00.000Z",
            "2030-01-17T00:15:00.000Z",
        ),
    ],
)
def test_custom_share_expiry_uses_instance_timezone(
    server, browser, zone, browser_zone, expected, edited
):
    context = browser.new_context(timezone_id=browser_zone)
    try:
        page = context.new_page()

        def config(route):
            response = route.fetch()
            route.fulfill(response=response, json={**response.json(), "timezone": zone})

        page.route("**/api/config", config)
        login(page, server.url)
        page.locator('summary[aria-label="Actions for 資料"]').click()
        page.get_by_role("button", name="Share Link", exact=True).click()
        page.get_by_label("Link label (optional)", exact=True).fill("Zone test")
        page.get_by_role("button", name="Custom", exact=True).click()
        if zone == "America/New_York":
            creates = []
            page.on(
                "request",
                lambda request: (
                    creates.append(request)
                    if request.method == "POST"
                    and urlparse(request.url).path == "/api/v1/shares"
                    else None
                ),
            )
            for value, message in (
                ("2030-03-10T02:30", "does not exist"),
                ("2030-11-03T01:30", "occurs twice"),
            ):
                page.locator("#share-custom-expiry").fill(value)
                page.get_by_role("button", name="Create Share Link", exact=True).click()
                expect(page.get_by_role("alert")).to_contain_text(message)
                assert not creates
        page.locator("#share-custom-expiry").fill("2030-01-15T18:00")
        with page.expect_request(
            lambda request: (
                urlparse(request.url).path == "/api/v1/shares"
                and request.method == "POST"
            )
        ) as created:
            page.get_by_role("button", name="Create Share Link", exact=True).click()
        assert created.value.post_data_json["expires_at"] == expected
        expect(page.get_by_label("Share Link", exact=True)).to_be_visible()
        page.get_by_role("button", name="Done", exact=True).click()
        share = page.request.get(server.url + "/api/v1/shares").json()["shares"][0]
        # A label-only edit must preserve the original seconds, not its minute input.
        assert page.request.patch(
            server.url + "/api/v1/shares",
            data={
                "share_id": share["id"],
                "expires_at": expected.replace(":00.000Z", ":37.000Z"),
            },
        ).ok
        page.goto(server.url + "/?view=shares")
        before = page.request.get(server.url + "/api/v1/shares").json()["shares"][0]
        page.get_by_role("button", name="Edit link Zone test", exact=True).click()
        expiry = page.get_by_label(f"Expiry date and time ({zone})", exact=True)
        expect(expiry).to_have_value("2030-01-15T18:00")
        page.get_by_label("Link label", exact=True).fill("Zone label-only")
        with page.expect_request(
            lambda request: (
                urlparse(request.url).path == "/api/v1/shares"
                and request.method == "PATCH"
            )
        ) as patched:
            page.get_by_role("button", name="Save changes", exact=True).click()
        assert "expires_at" not in patched.value.post_data_json
        expect(
            page.get_by_role("button", name="Edit link Zone label-only", exact=True)
        ).to_be_visible()
        after = page.request.get(server.url + "/api/v1/shares").json()["shares"][0]
        assert after["expires_at"] == before["expires_at"]
        page.get_by_role("button", name="Edit link Zone label-only", exact=True).click()
        expiry.fill("2030-01-16T19:15")
        with page.expect_request(
            lambda request: (
                urlparse(request.url).path == "/api/v1/shares"
                and request.method == "PATCH"
            )
        ) as patched:
            page.get_by_role("button", name="Save changes", exact=True).click()
        assert patched.value.post_data_json["expires_at"] == edited
        expect(page.get_by_role("dialog", name="Edit share link")).not_to_be_visible()
        if zone == "America/New_York":
            page.get_by_role(
                "button", name="Edit link Zone label-only", exact=True
            ).click()
            requests = []
            page.on(
                "request",
                lambda request: (
                    requests.append(request) if request.method == "PATCH" else None
                ),
            )
            for value, message in (
                ("2030-03-10T02:30", "does not exist"),
                ("2030-11-03T01:30", "occurs twice"),
            ):
                expiry.fill(value)
                page.get_by_role("button", name="Save changes", exact=True).click()
                expect(page.get_by_role("alert")).to_contain_text(message)
                assert not requests
            page.get_by_role("dialog", name="Edit share link").get_by_role(
                "button", name="Cancel"
            ).click()
            assert page.request.patch(
                server.url + "/api/v1/shares",
                data={"share_id": share["id"], "expires_at": "2030-11-03T06:30:37Z"},
            ).ok
            page.reload()
            before = page.request.get(server.url + "/api/v1/shares").json()["shares"][0]
            page.get_by_role(
                "button", name="Edit link Zone label-only", exact=True
            ).click()
            expect(expiry).to_have_value("2030-11-03T01:30")
            page.get_by_label("Link label", exact=True).fill("Fold kept")
            page.get_by_role("button", name="Save changes", exact=True).click()
            expect(
                page.get_by_role("button", name="Edit link Fold kept", exact=True)
            ).to_be_visible()
            after = page.request.get(server.url + "/api/v1/shares").json()["shares"][0]
            assert after["expires_at"] == before["expires_at"]
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=ARTIFACTS / f"expiry-{zone.replace('/', '-')}.png")
    finally:
        context.close()


def test_create_multiple_links_from_share_dialog(server, desktop):
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="資料", exact=True).focus()
    # Use the same per-item action as a person browsing their drive.
    for label, expiry in [("Alex", "1 day"), ("Project team", "Custom")]:
        page.locator('summary[aria-label="Actions for 資料"]').click()
        page.get_by_role("button", name="Share Link", exact=True).click()
        page.get_by_label("Link label (optional)", exact=True).fill(label)
        page.get_by_role("button", name=expiry, exact=True).click()
        if expiry == "Custom":
            page.get_by_label(re.compile(r"^Expiry date and time")).fill(
                "2030-01-01T12:00"
            )
        page.get_by_role("button", name="Create Share Link", exact=True).click()
        expect(page.get_by_label("Share Link", exact=True)).to_be_visible()
        page.get_by_role("button", name="Done", exact=True).click()
    rows = page.request.get(server.url + "/api/v1/shares").json()["shares"]
    assert {row["label"] for row in rows} == {"Alex", "Project team"}
    assert len({row["id"] for row in rows}) == 2


@pytest.mark.parametrize("kind", ["file", "folder"])
def test_same_item_links_keep_their_copy_edit_and_revoke_scope(server, desktop, kind):
    context, page = desktop
    context.grant_permissions(["clipboard-read", "clipboard-write"], origin=server.url)
    login(page, server.url)
    path = server.control()["seed"][kind]
    links = [
        page.request.post(
            server.url + "/api/v1/shares",
            data={"path": path, "label": label, "expires_in_days": days},
        ).json()
        for label, days in [("Review", 1), ("Archive", 30)]
    ]
    assert links[0]["auth"] != links[1]["auth"]
    page.goto(server.url + "/?view=shares")
    expect(page.locator(".share-row")).to_have_count(2)

    for link in links:
        row = page.locator(f'[data-share-id="{link["id"]}"]')
        expect(row).to_contain_text(link["label"])
        assert row.locator(".share-expiry time").evaluate(
            "(node, expiry) => Date.parse(node.dateTime) === Date.parse(expiry)",
            link["expires_at"],
        )
        copy = row.locator(".share-copy")
        expect(copy).to_have_text("Copy")
        copy.click()
        expect(copy).to_have_attribute(
            "aria-label", __import__("re").compile("^Link copied")
        )
        assert link["auth"] in page.evaluate("navigator.clipboard.readText()")

    first_row = page.locator(f'[data-share-id="{links[0]["id"]}"]')
    first_row.get_by_role("button", name="Edit link Review", exact=True).click()
    page.get_by_label("Link label", exact=True).fill("Review updated")
    page.get_by_role("button", name="Save changes", exact=True).click()
    expect(first_row).to_contain_text("Review updated")
    listed = page.request.get(server.url + "/api/v1/shares").json()["shares"]
    assert len(listed) == 2
    by_id = {link["id"]: link for link in listed}
    assert by_id[links[0]["id"]]["expires_at"] == links[0]["expires_at"]
    assert by_id[links[1]["id"]]["expires_at"] == links[1]["expires_at"]
    assert by_id[links[1]["id"]]["label"] == "Archive"

    first_row.get_by_role(
        "button", name=__import__("re").compile("^Revoke Link for ")
    ).click()
    dialog = page.get_by_role("dialog", name="Revoke This Link?", exact=True)
    expect(dialog).to_contain_text("Review updated")
    dialog.get_by_role("button", name="Revoke Link", exact=True).click()
    expect(page.locator(".share-row")).to_have_count(1)
    expect(
        page.get_by_role("group", name="Filter Shared Links").locator(
            'button[aria-pressed="true"]'
        )
    ).to_be_focused()

    for link, expected_status in [(links[0], 403), (links[1], 200)]:
        if kind == "folder":
            response = page.request.post(
                server.url + "/api/getDirectory",
                data={"path": "/share_" + path.strip("/"), "auth": link["auth"]},
            )
        else:
            response = page.request.head(
                server.url + "/file", params={"path": path, "auth": link["auth"]}
            )
        assert response.status == expected_status


@pytest.mark.parametrize("action", ["edit", "revoke"])
@pytest.mark.parametrize("late_result", ["snapshot", "error"])
def test_share_mutation_supersedes_pending_manual_refresh(
    server, desktop, action, late_result
):
    _, page = desktop
    login(page, server.url)
    path = server.control()["seed"]["file"]
    created = page.request.post(
        server.url + "/api/v1/shares",
        data={"path": path, "label": "Review", "expires_in_days": 7},
    )
    assert created.ok, created.text()
    share = created.json()
    page.goto(server.url + "/?view=shares")
    row = page.locator(f'[data-share-id="{share["id"]}"]')
    expect(row).to_contain_text("Review")
    snapshot = page.request.get(server.url + "/api/v1/shares").json()
    held = []
    reads = []

    def hold_first_read(route):
        if route.request.method != "GET":
            route.continue_()
            return
        reads.append(route.request)
        if len(reads) == 1:
            held.append(route)
        else:
            route.continue_()

    page.route("**/api/v1/shares{,?*}", hold_first_read)
    refresh = page.get_by_role("button", name="Refresh Shared Links", exact=True)
    with page.expect_request(
        lambda request: (
            request.url.split("?", 1)[0].endswith("/api/v1/shares")
            and request.method == "GET"
        )
    ):
        refresh.click()
    expect(refresh).to_be_disabled()
    assert len(held) == 1
    try:
        if action == "edit":
            row.get_by_role("button", name="Edit link Review", exact=True).click()
            page.get_by_label("Link label", exact=True).fill("Review updated")
            dialog = page.get_by_role("dialog", name="Edit share link", exact=True)
            submit = dialog.get_by_role("button", name="Save changes", exact=True)
            method = "PATCH"
        else:
            row.get_by_role(
                "button", name=__import__("re").compile("^Revoke Link for ")
            ).click()
            dialog = page.get_by_role("dialog", name="Revoke This Link?", exact=True)
            submit = dialog.get_by_role("button", name="Revoke Link", exact=True)
            method = "DELETE"
        with page.expect_response(
            lambda response: (
                response.url.split("?", 1)[0].endswith("/api/v1/shares")
                and response.request.method == method
            )
        ) as mutation:
            submit.click()
        assert mutation.value.ok, mutation.value.text()
        expect(dialog).to_have_count(0)
        # The mutation must load fresh state while the older snapshot is held.
        if action == "edit":
            expect(row).to_contain_text("Review updated")
        else:
            expect(row).to_have_count(0)
        assert len(reads) == 2
        expect(refresh).to_be_disabled()

        if late_result == "snapshot":
            held.pop().fulfill(json=snapshot)
        else:
            held.pop().fulfill(
                status=503, json={"detail": "Superseded share refresh failed"}
            )
        expect(refresh).to_be_enabled()
        if action == "edit":
            expect(row).to_contain_text("Review updated")
        else:
            expect(row).to_have_count(0)
        expect(page.locator(".page-load-error")).to_have_count(0)
        expect(page.locator(".toast")).to_have_count(0)

        if late_result == "error":
            page.unroute("**/api/v1/shares{,?*}", hold_first_read)
            page.route(
                "**/api/v1/shares{,?*}",
                lambda route: route.fulfill(
                    status=503, json={"detail": "Current share refresh failed"}
                ),
            )
            refresh.click()
            expect(page.locator(".page-load-error")).to_contain_text(
                "Current share refresh failed"
            )
            expect(page.locator(".toast-error")).to_contain_text(
                "Current share refresh failed"
            )
            retry = page.get_by_role("button", name="Try Again", exact=True)
            expect(retry).to_be_enabled()
            page.unroute("**/api/v1/shares{,?*}")
            retry.click()
            expect(page.locator(".page-load-error")).to_have_count(0)
            expect(page.locator(".toast:not(.toast-error)")).to_contain_text(
                "Shared links refreshed."
            )
    finally:
        for route in held:
            route.fulfill(json=snapshot)
        page.unroute_all(behavior="ignoreErrors")


def test_long_share_lists_open_in_parts(server, desktop):
    _, page = desktop
    login(page, server.url)
    shares = [
        {
            "id": f"link-{index:03}",
            "node_id": f"file-{index:03}",
            "path": f"/file-{index:03}",
            "folder_path": "/",
            "folder_label": "My Files",
            "name": f"Report {index:03}.txt",
            "type": "file",
            "created_at": "2026-01-01T00:00:00Z",
            "expires_at": None,
            "copyable": True,
            "open_count": 0,
        }
        for index in range(1, 151)
    ]
    page.route(
        "**/api/v1/shares?*",
        lambda route: route.fulfill(json={"shares": shares, "next_cursor": None}),
    )
    page.goto(server.url + "/?view=shares")
    rows = page.locator(".share-row")
    expect(rows).to_have_count(100)
    more = page.get_by_role("button", name="Show more links", exact=True)
    more.press("Enter")
    expect(rows).to_have_count(150)
    expect(more).to_have_count(0)
    # The button is gone, so focus continues at the first added link.
    expect(rows.nth(100).locator(".share-name")).to_be_focused()


def set_theme(page, theme):
    page.evaluate(
        """theme => {
            localStorage.setItem('tgdrive.appearance', theme);
            window.dispatchEvent(new CustomEvent(
                'tgdrive:appearance-changed', {detail: theme}
            ));
        }""",
        theme,
    )
    expect(page.locator("html")).to_have_attribute("data-theme", theme)


def capture(page, name):
    """The screen in both themes, on a laptop and on a phone."""
    for width, height in ((1536, 695), (390, 844)):
        page.set_viewport_size({"width": width, "height": height})
        for theme in ("light", "dark"):
            set_theme(page, theme)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.screenshot(
                path=ARTIFACTS / f"{name}-{theme}-{width}.png", animations="disabled"
            )
    set_theme(page, "light")
    page.set_viewport_size({"width": 1440, "height": 960})


def open_item_dialog(page, item, action):
    page.locator(f'summary[aria-label="Actions for {item}"]').click()
    page.get_by_role("button", name=action, exact=True).click()


# Safari only accepts a clipboard write that starts while the click is handled.
CLICK_ONLY_CLIPBOARD = """() => {
    let clicking = false;
    window.copied = [];
    window.addEventListener("click", () => {
        clicking = true;
        setTimeout(() => { clicking = false; });
    }, true);
    const allowed = () => clicking
        ? Promise.resolve()
        : Promise.reject(new DOMException("Not during a click", "NotAllowedError"));
    Object.defineProperty(navigator, "clipboard", {value: {
        write: ([item]) => allowed().then(async () => {
            const blob = await item.getType("text/plain");
            window.copied.push(await blob.text());
        }),
        writeText: (text) => allowed().then(() => { window.copied.push(text); }),
    }});
}"""


def test_download_links_have_their_own_tab(server, desktop):
    context, page = desktop
    context.grant_permissions(["clipboard-read", "clipboard-write"], origin=server.url)
    login(page, server.url)
    path = server.control()["seed"]["file"]
    made = page.request.post(server.url + "/api/v1/download-links", data={"path": path})
    download = made.json()
    for label, item in (("Alex", path), ("Team", server.control()["seed"]["folder"])):
        assert page.request.post(
            server.url + "/api/v1/shares", data={"path": item, "label": label}
        ).ok
    page.goto(server.url + "/?view=shares")
    shares = page.get_by_role("tab", name=re.compile("^Share Links"))
    downloads = page.get_by_role("tab", name=re.compile("^Download Links"))
    expect(shares).to_have_text(re.compile(r"Share Links\s*2"))
    expect(downloads).to_have_text(re.compile(r"Download Links\s*1"))
    rows = page.locator(".share-row")
    expect(rows).to_have_count(2)
    capture(page, "shared-links-share-tab")

    shares.focus()
    page.keyboard.press("ArrowRight")
    expect(downloads).to_have_attribute("aria-selected", "true")
    expect(rows).to_have_count(1)
    expect(page.locator(".share-opens")).to_have_count(0)
    expect(page.locator(".share-embed-copy")).to_have_count(0)
    capture(page, "shared-links-download-tab")
    rows.locator(".share-copy").click()
    expect(rows.locator(".share-copy")).to_have_attribute(
        "aria-label", re.compile("^Link copied")
    )
    copied = urlparse(page.evaluate("navigator.clipboard.readText()"))
    assert f"{copied.scheme}://{copied.netloc}" == server.url
    assert copied.path == "/file"
    assert parse_qs(copied.query) == {
        "path": ["/" + path.rsplit("/", 1)[-1]],
        "auth": parse_qs(urlparse(download["url"]).query)["auth"],
        "download": ["1"],
    }

    rows.get_by_role("button", name=re.compile("^Edit link")).click()
    dialog = page.get_by_role("dialog", name="Edit download link", exact=True)
    expect(dialog.get_by_label(re.compile("password", re.IGNORECASE))).to_have_count(0)
    dialog.get_by_label("Link label", exact=True).fill("For the office")
    dialog.get_by_role("button", name="Save changes", exact=True).click()
    expect(dialog).to_have_count(0)
    expect(rows).to_contain_text("For the office")
    expect(downloads).to_have_text(re.compile(r"Download Links\s*1"))

    # Searching in one tab still shows that the other one has the match.
    search = page.get_by_role("searchbox", name="Search Shared Links", exact=True)
    search.fill("alex")
    expect(downloads).to_have_text(re.compile(r"Download Links\s*0"))
    expect(shares).to_have_text(re.compile(r"Share Links\s*1"))
    expect(
        page.get_by_role("heading", name="No Matching Download Links")
    ).to_be_visible()


def test_download_link_dialog_shows_extends_and_adds_links(server, desktop):
    context, page = desktop
    context.grant_permissions(["clipboard-read", "clipboard-write"], origin=server.url)
    login(page, server.url)
    folder = server.control()["seed"]["folder"]
    page.goto(server.url + "/?path=" + folder)
    name = page.locator('.file-row[data-kind="file"]').first.get_attribute(
        "data-item-id"
    )
    row = page.locator(f'[data-item-id="{name}"]')
    row.locator('summary[aria-label^="Actions for "]').click()
    page.get_by_role("button", name="Copy Download Link", exact=True).click()
    dialog = page.get_by_role("dialog", name="Copy Download Link", exact=True)
    expect(dialog.get_by_role("button", name="1 day", exact=True)).to_have_attribute(
        "aria-pressed", "true"
    )
    expect(dialog).not_to_contain_text("password-protected")
    capture(page, "download-link-new")
    dialog.get_by_role("button", name="7 days", exact=True).click()
    dialog.get_by_role("button", name="Create and Copy Link", exact=True).click()
    expect(dialog).to_contain_text("7 days left")
    address = dialog.get_by_label("Download link", exact=True)
    first = address.input_value()
    assert first.startswith(server.url + "/file?")
    assert page.evaluate("navigator.clipboard.readText()") == first
    dialog.get_by_role("button", name="Close Dialog", exact=True).click()

    # A protected link on a folder above also covers this file.
    assert page.request.post(
        server.url + "/api/v1/shares", data={"path": folder, "password": "secret"}
    ).ok
    row.locator('summary[aria-label^="Actions for "]').click()
    page.get_by_role("button", name="Copy Download Link", exact=True).click()
    expect(dialog).to_contain_text("7 days left")
    expect(dialog).to_contain_text("does not ask for that password")
    capture(page, "download-link-active")
    dialog.get_by_role("button", name="Extend", exact=True).click()
    expect(dialog.get_by_role("button", name="1 day", exact=True)).to_be_disabled()
    expect(dialog.get_by_role("button", name="7 days", exact=True)).to_be_focused()
    capture(page, "download-link-extend")
    dialog.get_by_role("button", name="30 days", exact=True).click()
    dialog.get_by_role("button", name="Extend Link", exact=True).click()
    expect(dialog).to_contain_text("30 days left")
    dialog.get_by_role("button", name="Copy Link", exact=True).click()
    expect(address).to_have_value(first)

    dialog.get_by_role("button", name="New Link", exact=True).click()
    expect(dialog).to_contain_text("The current link keeps working.")
    dialog.get_by_role("button", name="Create and Copy Link", exact=True).click()
    expect(dialog).to_contain_text("24 hours left")
    second = address.input_value()
    assert second != first
    assert page.evaluate("navigator.clipboard.readText()") == second
    listed = page.request.get(server.url + "/api/v1/shares").json()["shares"]
    downloads = [link for link in listed if link["kind"] == "download"]
    lifetimes = sorted(
        round(
            (datetime.fromisoformat(link["expires_at"]) - datetime.now(UTC))
            / timedelta(days=1)
        )
        for link in downloads
    )
    assert lifetimes == [1, 30]
    for link in (first, second):
        assert page.request.head(link).ok


def test_links_copy_in_one_tap_when_only_the_click_may_write(server, desktop):
    _, page = desktop
    page.add_init_script(f"({CLICK_ONLY_CLIPBOARD})()")
    login(page, server.url)
    seed = server.control()["seed"]
    # The answer always arrives well after the click has finished.
    page.route(
        re.compile(r"/api/v1/(shares/link|download-links)$"),
        lambda route: (page.wait_for_timeout(150), route.continue_()),
    )
    for route, path in (
        ("/api/v1/shares", seed["folder"]),
        ("/api/v1/download-links", seed["file"]),
    ):
        assert page.request.post(server.url + route, data={"path": path}).ok
    page.goto(server.url + "/?view=shares")
    for button, expected in (
        (".share-copy", "/share_"),
        (".share-embed-copy", "/embed"),
    ):
        page.locator(button).click()
        expect(page.locator(button)).to_have_attribute(
            "aria-label", re.compile("copied")
        )
        assert expected in page.evaluate("decodeURIComponent(window.copied.at(-1))")
    page.get_by_role("tab", name=re.compile("^Download Links")).click()
    page.locator(".share-copy").click()
    expect(page.locator(".share-copy")).to_have_attribute(
        "aria-label", re.compile("^Link copied")
    )
    assert "download=1" in page.evaluate("window.copied.at(-1)")

    page.goto(server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    open_item_dialog(page, "sample.json", "Copy Download Link")
    dialog = page.get_by_role("dialog", name="Copy Download Link", exact=True)
    dialog.get_by_role("button", name="Create and Copy Link", exact=True).click()
    expect(dialog.get_by_role("status")).to_have_text("Download link copied.")
    assert (
        page.evaluate("window.copied.at(-1)")
        == dialog.get_by_label("Download link", exact=True).input_value()
    )


def test_a_failed_copy_shows_the_address_or_the_real_reason(server, desktop):
    _, page = desktop
    page.add_init_script(
        "Object.defineProperty(navigator, 'clipboard', {get: () => undefined})"
    )
    login(page, server.url)
    path = server.control()["seed"]["file"]
    assert page.request.post(
        server.url + "/api/v1/download-links", data={"path": path}
    ).ok
    page.goto(server.url + "/?view=shares")
    page.get_by_role("tab", name=re.compile("^Download Links")).click()
    copy = page.locator(".share-copy")
    copy.click()
    manual = page.get_by_role("dialog", name="Copy Download Link", exact=True)
    expect(manual.get_by_label("Download Link", exact=True)).to_have_value(
        re.compile(re.escape(server.url) + "/file.+download=1")
    )
    manual.get_by_role("button", name="Done", exact=True).click()
    page.route(
        "**/api/v1/shares/link",
        lambda route: route.fulfill(status=409, json={"detail": "Drive is paused"}),
    )
    copy.click()
    expect(page.locator(".toast-error")).to_contain_text("Drive is paused")
    expect(manual).to_have_count(0)
    expect(copy).to_have_attribute("aria-label", re.compile("^Copy link"))


def test_trash_asks_only_when_it_would_revoke_active_links(server, desktop):
    _, page = desktop
    login(page, server.url)
    seed = server.control()["seed"]
    for route in ("/api/v1/shares", "/api/v1/download-links"):
        assert page.request.post(server.url + route, data={"path": seed["file"]}).ok
    trashed = []
    page.on(
        "request",
        lambda request: (
            trashed.append(request.post_data_json)
            if request.url.endswith("/api/v1/nodes/bulk")
            else None
        ),
    )
    page.goto(server.url)
    open_item_dialog(page, "資料", "Move to Trash")
    dialog = page.get_by_role(
        "dialog", name="Move to Trash and Revoke Links?", exact=True
    )
    expect(dialog).to_contain_text("“資料” and its contents have 2 active links.")
    capture(page, "trash-warning")
    dialog.get_by_role("button", name="Cancel", exact=True).click()
    expect(dialog).to_have_count(0)
    assert not trashed
    expect(page.get_by_role("button", name="資料", exact=True)).to_be_visible()

    # Cancelling keeps the selection for another action.
    page.get_by_role("button", name="Select", exact=True).click()
    page.get_by_role("checkbox", name="Select 資料", exact=True).check()
    page.get_by_role("button", name="Trash", exact=True).click()
    dialog.get_by_role("button", name="Cancel", exact=True).click()
    expect(page.get_by_role("checkbox", name="Select 資料", exact=True)).to_be_checked()
    page.get_by_role("button", name="Trash", exact=True).click()
    dialog.get_by_role("button", name="Move to Trash", exact=True).click()
    expect(dialog).to_have_count(0)
    expect(page.locator(".toast")).to_contain_text("The links no longer work.")
    expect(page.get_by_role("button", name="資料", exact=True)).to_have_count(0)
    assert page.request.get(server.url + "/api/v1/shares").json()["shares"] == []

    open_item_dialog(page, "Preview samples", "Move to Trash")
    expect(page.locator(".toast")).to_contain_text("Moved to Trash.")
    expect(page.locator(".toast")).not_to_contain_text("links")
    expect(dialog).to_have_count(0)
    assert len(trashed) == 2

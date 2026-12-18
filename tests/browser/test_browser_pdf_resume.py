"""Page-only PDF resume keeps owner and anonymous reading separate."""

from __future__ import annotations

import time

import pytest

from tests.browser.test_browser_e2e import (
    assert_pdf_canvas_budget,
    assert_rendered_pdf_page,
)
from tests.support.browser_fixtures import (
    ARTIFACTS,
    expect,
    login,
    preview_dialog,
)

pytestmark = pytest.mark.e2e
pytest_plugins = ("tests.support.browser_fixtures",)


def _open_pdf(page):
    file = page.get_by_role("button", name="long.pdf", exact=True)
    identity = file.locator("xpath=ancestor::*[@data-item-id][1]").get_attribute(
        "data-item-id"
    )
    assert identity
    file.press("Enter")
    dialog = preview_dialog(page)
    expect(dialog.get_by_label("Page", exact=True)).to_be_enabled()
    return dialog, identity


def _page(dialog, number):
    field = dialog.get_by_label("Page", exact=True)
    field.fill(str(number))
    field.press("Enter")
    expect(field).to_have_value(str(number))


def _progress_url(server, identity: str) -> str:
    return server.url + f"/api/v1/files/{identity}/progress?kind=pdf"


def _session_url(server, identity: str) -> str:
    return server.url + f"/api/v1/files/{identity}/progress/session?kind=pdf"


def _is_pdf_progress_url(url: str) -> bool:
    return "/progress" in url and "kind=pdf" in url and "/progress/session" not in url


def _is_pdf_session_url(url: str) -> bool:
    return "/progress/session" in url and "kind=pdf" in url


def _saved(page, server, identity, number):
    deadline = time.monotonic() + 10
    value = None
    while time.monotonic() < deadline:
        response = page.request.get(_progress_url(server, identity))
        assert response.ok, response.text()
        value = response.json()["progress"]
        if value and value["page_number"] == number:
            assert value["page_count"] == 12
            return value
        page.wait_for_timeout(50)
    pytest.fail(f"Saved PDF page did not reach {number}: {value}")


def test_owner_pdf_page_crosses_contexts_without_device_import(
    server, desktop, browser
):
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).press("Enter")
    dialog, identity = _open_pdf(page)
    assert_rendered_pdf_page(page, "long.pdf", 1)
    _page(dialog, 7)
    assert_rendered_pdf_page(page, "long.pdf", 7)
    _saved(page, server, identity, 7)
    other_context = browser.new_context(viewport={"width": 390, "height": 844})
    other_context.tracing.start(screenshots=True, snapshots=True, sources=True)
    try:
        other = other_context.new_page()
        other.add_init_script(
            "localStorage.setItem('tgdrive.pdf.positions.v1:share',"
            "JSON.stringify({['"
            + identity
            + "']:{page_number:2,page_count:12,updated_at:1}}))"
        )
        login(other, server.url)
        session = other.request.get(server.url + "/api/v1/session")
        assert session.ok and session.json()["authenticated"] is True
        other.get_by_role("button", name="Preview samples", exact=True).press("Enter")
        with other.expect_response(
            lambda response: (
                response.request.method == "GET" and _is_pdf_progress_url(response.url)
            )
        ) as saved_response:
            other_dialog, _ = _open_pdf(other)
        assert saved_response.value.ok
        assert saved_response.value.json()["progress"]["page_number"] == 7
        expect(other_dialog.get_by_label("Page", exact=True)).to_have_value("7")
        assert_rendered_pdf_page(other, "long.pdf", 7)
        assert_pdf_canvas_budget(other_dialog)
        other_dialog.get_by_role("button", name="Next page", exact=True).click()
        expect(other_dialog.get_by_label("Page", exact=True)).to_have_value("8")
        other_dialog.get_by_role("button", name="Previous page", exact=True).click()
        expect(other_dialog.get_by_label("Page", exact=True)).to_have_value("7")
        _page(other_dialog, 9)
        other.screenshot(path=ARTIFACTS / "pdf-owner-resume-mobile.png", full_page=True)
        saved = _saved(other, server, identity, 9)
        with page.expect_response(
            lambda response: (
                response.request.method == "PUT"
                and _is_pdf_progress_url(response.url)
                and response.request.post_data_json["final"]
            )
        ) as stale:
            dialog.get_by_role("button", name="Close Preview", exact=True).click()
        assert stale.value.status == 409
        assert stale.value.json()["code"] == "PDF_PROGRESS_SESSION_CHANGED"
        assert _saved(other, server, identity, 9) == saved
        other_dialog.get_by_role("button", name="Close Preview", exact=True).click()
        dialog, _ = _open_pdf(page)
        expect(dialog.get_by_label("Page", exact=True)).to_have_value("9")
        assert_rendered_pdf_page(page, "long.pdf", 9)
    finally:
        other_context.tracing.stop(path=ARTIFACTS / "pdf-resume-second-context.zip")
        other_context.close()


def test_foregrounded_passive_pdf_tab_takes_over_on_navigation(server, desktop):
    context, older = desktop
    login(older, server.url)
    older.get_by_role("button", name="Preview samples", exact=True).press("Enter")
    expect(older.get_by_role("button", name="long.pdf", exact=True)).to_be_visible()
    folder_url = older.url
    old_dialog, identity = _open_pdf(older)
    newer = context.new_page()
    newer.goto(folder_url)
    # Both tabs open the PDF before either claims the bookmark.
    new_dialog, _ = _open_pdf(newer)
    assert_rendered_pdf_page(newer, "long.pdf", 1)
    older.bring_to_front()
    _page(old_dialog, 4)
    _saved(older, server, identity, 4)
    newer.bring_to_front()
    with newer.expect_response(
        lambda response: (
            response.request.method == "GET" and _is_pdf_session_url(response.url)
        )
    ) as preflight:
        newer.evaluate("window.dispatchEvent(new Event('focus'))")
    assert preflight.value.ok and preflight.value.json()["generation"]
    _page(new_dialog, 8)
    saved = _saved(newer, server, identity, 8)
    with older.expect_response(
        lambda response: (
            response.request.method == "PUT"
            and _is_pdf_progress_url(response.url)
            and response.request.post_data_json["final"]
        )
    ) as stale:
        old_dialog.get_by_role("button", name="Close Preview", exact=True).click()
    assert stale.value.status == 409
    assert _saved(newer, server, identity, 8) == saved


def test_pdf_pointer_and_boundary_scroll_do_not_claim_progress(server, desktop):
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).press("Enter")
    activations = []
    page.on(
        "request",
        lambda request: (
            activations.append(request)
            if request.method == "POST" and _is_pdf_session_url(request.url)
            else None
        ),
    )
    dialog, identity = _open_pdf(page)
    assert_rendered_pdf_page(page, "long.pdf", 1)
    region = dialog.get_by_role("region", name="long.pdf PDF pages")
    region.click()
    region.hover()
    page.mouse.wheel(0, -300)
    expect(dialog.get_by_label("Page", exact=True)).to_have_value("1")
    assert page.request.get(_progress_url(server, identity)).json() == {
        "progress": None
    }
    assert activations == []
    _page(dialog, 5)
    _saved(page, server, identity, 5)
    assert len(activations) == 1


def test_anonymous_pdf_tabs_keep_newer_local_position(server, browser, desktop):
    _, owner = desktop
    login(owner, server.url)
    folder = owner.get_by_role("button", name="Preview samples", exact=True)
    folder_id = folder.locator("xpath=ancestor::*[@data-item-id][1]").get_attribute(
        "data-item-id"
    )
    assert folder_id
    folder.press("Enter")
    _, identity = _open_pdf(owner)
    share = owner.request.post(
        server.url + "/api/v1/shares", data={"path": "/" + folder_id}
    ).json()
    url = server.url + "/?path=/share_" + folder_id + "&auth=" + share["auth"]
    context = browser.new_context()
    key = "tgdrive.pdf.positions.v1:share"
    try:
        older = context.new_page()
        older.goto(url)
        old_dialog, _ = _open_pdf(older)
        _page(old_dialog, 4)
        older.wait_for_function(
            "([key,id])=>JSON.parse(localStorage.getItem(key))?.[id]?.page_number===4",
            arg=[key, identity],
        )
        newer = context.new_page()
        newer.goto(url)
        new_dialog, _ = _open_pdf(newer)
        expect(new_dialog.get_by_label("Page", exact=True)).to_have_value("4")
        _page(new_dialog, 8)
        newer.wait_for_function(
            "([key,id])=>JSON.parse(localStorage.getItem(key))?.[id]?.page_number===8",
            arg=[key, identity],
        )
        old_dialog.get_by_role("button", name="Close Preview", exact=True).click()
        # Drain an ownership transaction in the live page after the dialog closes.
        older.evaluate("""() => new Promise((resolve, reject) => {
          const open = indexedDB.open('tgdrive.reader-ownership', 1);
          open.onerror = () => reject(open.error);
          open.onsuccess = () => {
            const db = open.result;
            const tx = db.transaction('owners', 'readwrite');
            tx.objectStore('owners').get('pdf:share');
            tx.oncomplete = () => { db.close(); resolve(); };
            tx.onabort = () => { db.close(); reject(tx.error); };
          };
        })""")
        old_dialog, _ = _open_pdf(older)
        expect(old_dialog.get_by_label("Page", exact=True)).to_have_value("8")

        # A BFCache checkpoint is synchronous and leaves this reader able to save.
        owner_key = "tgdrive.reader-owner:pdf:share:" + identity
        next_page = new_dialog.locator('[data-page-number="9"]')
        expect(next_page).to_have_count(1)
        assert (
            next_page.evaluate(
                """(node, key) => {
          node.closest('.pdf-scroll').scrollTop = parseFloat(node.style.top);
          window.dispatchEvent(new PageTransitionEvent('pagehide', {persisted: true}));
          const slot = key + ':' + localStorage.getItem(key);
          return JSON.parse(localStorage.getItem(slot))?.page_number;
        }""",
                owner_key,
            )
            == 9
        )
        _page(new_dialog, 10)
        newer.wait_for_function(
            """([key, ownerKey, id]) => {
          const slot = ownerKey + ':' + localStorage.getItem(ownerKey);
          return JSON.parse(localStorage.getItem(key))?.[id]?.page_number === 10
            && localStorage.getItem(slot) === null;
        }""",
            arg=[key, owner_key, identity],
        )

        # Scroll and reload in one JS task before a regular save can see the new page.
        next_page = new_dialog.locator('[data-page-number="11"]')
        expect(next_page).to_have_count(1)
        with newer.expect_navigation(wait_until="domcontentloaded"):
            next_page.evaluate("""node => {
              node.closest('.pdf-scroll').scrollTop = parseFloat(node.style.top);
              location.reload();
            }""")
        new_dialog = preview_dialog(newer)
        expect(new_dialog.get_by_label("Page", exact=True)).to_have_value("11")
        assert owner.request.get(_progress_url(server, identity)).json() == {
            "progress": None
        }
    finally:
        context.close()


def test_pdf_manual_navigation_wins_over_late_saved_page(server, desktop):
    _, page = desktop
    page.add_init_script("""{
      const original=window.fetch;
      window.fetch=(url,options)=>String(url).includes('/progress?kind=pdf')
        && (!options?.method || options.method==='GET')
        ? original(url,{...options,signal:undefined}):original(url,options);
    }""")
    held = []

    def delay_read(route):
        if route.request.method == "GET":
            held.append(route)
        else:
            route.continue_()

    page.route("**/api/v1/files/*/progress?kind=pdf", delay_read)
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).press("Enter")
    dialog, identity = _open_pdf(page)
    assert_rendered_pdf_page(page, "long.pdf", 1)
    _page(dialog, 5)
    _saved(page, server, identity, 5)
    assert held
    held.pop().fulfill(
        json={"progress": {"page_number": 8, "page_count": 12, "updated_at": 1}}
    )
    expect(dialog.get_by_label("Page", exact=True)).to_have_value("5")
    assert_rendered_pdf_page(page, "long.pdf", 5)


def test_pdf_count_mismatch_does_not_restore_or_overwrite_before_navigation(
    server, desktop
):
    _, page = desktop
    writes = []
    page.on(
        "request",
        lambda request: (
            writes.append(request)
            if "/progress" in request.url
            and "kind=pdf" in request.url
            and request.method in {"POST", "PUT"}
            else None
        ),
    )

    def mismatch(route):
        if route.request.method == "GET":
            route.fulfill(
                json={"progress": {"page_number": 8, "page_count": 99, "updated_at": 1}}
            )
        else:
            route.continue_()

    page.route("**/api/v1/files/*/progress?kind=pdf", mismatch)
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).press("Enter")
    dialog, identity = _open_pdf(page)
    assert_rendered_pdf_page(page, "long.pdf", 1)
    expect(
        dialog.get_by_role("status").filter(has_text="different PDF page count")
    ).to_be_visible()
    assert writes == []
    _page(dialog, 3)
    _saved(page, server, identity, 3)


@pytest.mark.parametrize("blocked", [False, True])
def test_anonymous_pdf_page_stays_local_and_storage_failure_keeps_reader_usable(
    server, desktop, browser, blocked
):
    _, owner = desktop
    login(owner, server.url)
    owner.get_by_role("button", name="Preview samples", exact=True).press("Enter")
    dialog, identity = _open_pdf(owner)
    _page(dialog, 6)
    dialog.get_by_role("button", name="Close Preview", exact=True).click()
    before = _saved(owner, server, identity, 6)
    response = owner.request.post(
        server.url + "/api/v1/shares", data={"path": "/" + identity}
    )
    assert response.ok
    token = response.json()["auth"]
    context = browser.new_context(viewport={"width": 390, "height": 844})
    try:
        public = context.new_page()
        if blocked:
            public.add_init_script("""{
              const read=Storage.prototype.getItem,write=Storage.prototype.setItem;
              Storage.prototype.getItem=function(key){
                if(key.startsWith('tgdrive.pdf.')) throw Error('Storage blocked');
                return read.call(this,key);
              };
              Storage.prototype.setItem=function(key,value){
                if(key.startsWith('tgdrive.pdf.')) throw Error('Storage blocked');
                return write.call(this,key,value);
              };
            }""")
        requests = []
        public.on(
            "request",
            lambda request: (
                requests.append(request.url)
                if "/progress" in request.url and "kind=pdf" in request.url
                else None
            ),
        )
        public.goto(server.url + "/embed?path=/" + identity + "&auth=" + token)
        shared = public.locator("dialog.file-preview:not(.file-details)")
        expect(shared).to_be_visible()
        expect(
            shared.get_by_role("button", name="Close Preview", exact=True)
        ).to_have_count(0)
        expect(
            shared.get_by_role("link", name="Download Original", exact=True)
        ).to_be_visible()
        assert_rendered_pdf_page(public, "long.pdf", 1)
        _page(shared, 4)
        assert_rendered_pdf_page(public, "long.pdf", 4)
        if blocked:
            expect(
                shared.get_by_role("status").filter(
                    has_text="Browser storage is unavailable"
                )
            ).to_be_visible()
            assert public.evaluate("document.documentElement.scrollWidth <= innerWidth")
            public.screenshot(
                path=ARTIFACTS / "pdf-local-storage-unavailable-mobile.png",
                full_page=True,
            )
        public.reload()
        shared = public.locator("dialog.file-preview:not(.file-details)")
        expect(shared).to_be_visible()
        expect(
            shared.get_by_role("button", name="Close Preview", exact=True)
        ).to_have_count(0)
        expect(shared.get_by_label("Page", exact=True)).to_have_value(
            "1" if blocked else "4"
        )
        assert requests == []
        assert _saved(owner, server, identity, 6) == before
    finally:
        context.close()


def test_reopening_pdf_waits_for_its_last_page_to_save(server, desktop):
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).press("Enter")
    dialog, identity = _open_pdf(page)
    _page(dialog, 3)
    _saved(page, server, identity, 3)
    url = "**/api/v1/files/" + identity + "/progress?kind=pdf"
    pending = []
    reads = []

    def delay_close(route):
        if route.request.method == "PUT":
            if route.request.post_data_json["final"]:
                pending.append(route)
            else:
                # Leave only the close write able to persist the last page.
                route.fulfill(status=503, json={"detail": "Synthetic delay"})
        else:
            reads.append(route.request)
            route.continue_()

    page.route(url, delay_close)
    _page(dialog, 10)
    with page.expect_request(
        lambda req: req.method == "PUT" and req.post_data_json["final"]
    ):
        dialog.get_by_role("button", name="Close Preview", exact=True).click()
    dialog, _ = _open_pdf(page)
    expect(dialog.locator("canvas").first).to_be_visible()
    assert len(pending) == 1
    assert pending[0].request.post_data_json["page_number"] == 10
    assert not reads, (
        "The newly opened reader fetched an earlier page before the close save"
    )
    with page.expect_response(
        lambda response: (
            _is_pdf_progress_url(response.url) and response.request.method == "GET"
        )
    ):
        pending.pop().continue_()
    expect(dialog.get_by_label("Page", exact=True)).to_have_value("10")
    assert_rendered_pdf_page(page, "long.pdf", 10)
    page.reload()
    expect(preview_dialog(page).get_by_label("Page", exact=True)).to_have_value("10")

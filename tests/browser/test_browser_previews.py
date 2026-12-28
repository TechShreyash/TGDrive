"""Document, SVG, image, audio, error-retry, and unsupported file details previews."""

from __future__ import annotations

import base64
import time
from pathlib import Path
from typing import Any

import pytest

from tests.support.browser_fixtures import (
    ARTIFACTS,
    Server,
    expect,
    login,
    preview_dialog,
)
from tests.support.browser_helpers import (
    assert_pdf_canvas_budget,
    assert_pdf_header_layout,
    assert_rendered_pdf_page,
    file_details_dialog,
)

pytestmark = pytest.mark.e2e
pytest_plugins = ("tests.support.browser_fixtures",)


def test_svg_preview_renders_as_image_and_downloads_original(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    external_requests: list[str] = []
    page.on(
        "request",
        lambda request: (
            external_requests.append(request.url)
            if "svg-external.invalid" in request.url
            else None
        ),
    )
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="sample.svg", exact=True).dblclick()
    dialog = preview_dialog(page)
    image = dialog.get_by_role("img", name="sample.svg", exact=True)
    expect(image).to_be_visible()
    expect(
        dialog.locator(".preview-surface").locator("pre, iframe, object, embed, svg")
    ).to_have_count(0)
    page.wait_for_function(
        "() => { const img=document.querySelector('dialog img'); "
        "return img && img.complete && img.naturalWidth === 120; }"
    )
    pixel = image.evaluate("""img => {
        const canvas=document.createElement('canvas');
        canvas.width=120; canvas.height=80;
        const ctx=canvas.getContext('2d');
        ctx.drawImage(img,0,0);
        return Array.from(ctx.getImageData(40,40,1,1).data);
    }""")
    assert pixel == [24, 160, 88, 255], "SVG styles must render in image mode"
    assert page.evaluate("window.svgPreviewExecuted") is None
    assert external_requests == []
    with page.expect_download() as result:
        dialog.get_by_role("link", name="Download Original", exact=True).click()
    download = result.value
    assert download.suggested_filename == "sample.svg"
    original = Path(download.path()).read_bytes()
    assert original == (
        b'<svg xmlns="http://www.w3.org/2000/svg" width="120" height="80">'
        b"<style>rect{fill:rgb(24,160,88)}</style>"
        b'<rect width="120" height="80"/>'
        b"<script>parent.svgPreviewExecuted=true</script>"
        b'<image href="https://svg-external.invalid/track.png" '
        b'width="1" height="1"/>'
        b"</svg>"
    )
    dialog.get_by_role("button", name="Close Preview", exact=True).click()


@pytest.mark.browser_fast
def test_safe_document_previews_download_and_pdf_canvas(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="sample.json", exact=True).dblclick()
    dialog = preview_dialog(page)
    source = dialog.get_by_role("region", name="Contents of sample.json", exact=True)
    expect(source).to_be_visible()
    expect(source).to_contain_text('"message": "<img src=x onerror=alert(1)>"')
    assert dialog.locator("img").count() == 0
    page.get_by_label("Wrap Lines", exact=True).uncheck()
    expect(dialog.locator("pre")).not_to_have_class("wrap-lines")
    with page.expect_download() as result:
        dialog.get_by_role("link", name="Download Original", exact=True).click()
    download = result.value
    assert download.suggested_filename == "sample.json"
    assert (
        Path(download.path()).read_bytes()
        == b'{"message":"<img src=x onerror=alert(1)>","count":3}'
    )
    dialog.get_by_role("button", name="Close Preview", exact=True).click()
    page.get_by_role("button", name="source.html", exact=True).dblclick()
    dialog = preview_dialog(page)
    expect(dialog.locator("pre")).to_contain_text("<script>")
    assert page.evaluate("window.previewExecuted") is None
    dialog.get_by_role("button", name="Close Preview", exact=True).click()
    page.get_by_role("button", name="reports.csv", exact=True).dblclick()
    dialog = preview_dialog(page)
    expect(dialog.locator("pre")).to_contain_text("name,value")
    dialog.get_by_role("button", name="Close Preview", exact=True).click()
    page.get_by_role("button", name="sample.pdf", exact=True).dblclick()
    dialog = preview_dialog(page)
    scroll = dialog.locator(".pdf-scroll")
    expect(scroll).to_be_visible()
    assert_rendered_pdf_page(page, "sample.pdf", 1)
    assert_pdf_header_layout(page, dialog)
    expect(
        dialog.locator('.pdf-page[data-page-number="1"] .pdf-text-layer')
    ).to_contain_text("TGDrive PDF preview page 1")
    expect(
        dialog.get_by_role("button", name="Previous PDF page", exact=True)
    ).to_have_count(0)
    expect(
        dialog.get_by_role("button", name="Next PDF page", exact=True)
    ).to_have_count(0)
    expect(dialog.get_by_text("Page text", exact=True)).to_have_count(0)
    assert scroll.evaluate("element=>element.scrollHeight>element.clientHeight")
    for number in (2, 3):
        if number == 2:
            scroll.evaluate(
                "element=>element.scrollTop=(element.scrollHeight-element.clientHeight)/2"
            )
        else:
            scroll.evaluate("element=>element.scrollTop=element.scrollHeight")
        assert_rendered_pdf_page(page, "sample.pdf", number)
        expect(
            dialog.locator(f'.pdf-page[data-page-number="{number}"] .pdf-text-layer')
        ).to_contain_text(f"TGDrive PDF preview page {number}")
        assert_pdf_canvas_budget(dialog)
    zoom = dialog.get_by_label("PDF zoom", exact=True)
    initial_zoom = zoom.inner_text()
    dialog.get_by_role("button", name="Zoom in", exact=True).click()
    expect(zoom).not_to_have_text(initial_zoom)
    assert_pdf_canvas_budget(dialog)
    dialog.get_by_role("button", name="Zoom Out", exact=True).click()
    expect(zoom).to_have_text(initial_zoom)
    # Fit modes are items in the zoom menu.
    dialog.get_by_role("button", name="PDF View Options", exact=True).click()
    dialog.get_by_role("button", name="Fit Width", exact=True).click()
    expect(dialog.locator('[aria-label="Fit Width"]')).to_have_attribute(
        "aria-pressed", "true"
    )
    assert_pdf_canvas_budget(dialog)
    page.screenshot(path=ARTIFACTS / "preview-desktop.png", full_page=False)
    page.set_viewport_size({"width": 390, "height": 844})
    preview_dialog(page)
    assert_pdf_header_layout(page, dialog)
    options = dialog.get_by_role("button", name="PDF View Options", exact=True)
    expect(options).to_be_visible()
    expect(dialog.get_by_role("button", name="Zoom in", exact=True)).not_to_be_visible()
    options.click()
    mobile_zoom = dialog.get_by_label("PDF zoom", exact=True)
    previous_zoom = mobile_zoom.inner_text()
    dialog.get_by_role("button", name="Zoom in", exact=True).click()
    expect(mobile_zoom).not_to_have_text(previous_zoom)
    dialog.get_by_role("button", name="Zoom Out", exact=True).click()
    expect(mobile_zoom).to_have_text(previous_zoom)
    dialog.get_by_role("button", name="Fit Width", exact=True).click()
    page.keyboard.press("Escape")
    expect(dialog).to_be_visible()
    expect(options).to_be_focused()
    expect(dialog.get_by_role("button", name="Zoom in", exact=True)).not_to_be_visible()
    page.screenshot(path=ARTIFACTS / "preview-mobile.png", full_page=False)
    page.set_viewport_size({"width": 320, "height": 740})
    preview_dialog(page)
    options.click()
    toolbar = dialog.get_by_role("dialog", name="PDF View Options", exact=True)
    expect(toolbar).to_be_visible()
    bounds = toolbar.bounding_box()
    assert bounds is not None
    assert bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= 320
    assert bounds["y"] >= 0 and bounds["y"] + bounds["height"] <= 740
    dialog.get_by_role("button", name="Fit Width", exact=True).click()
    expect(
        dialog.get_by_role("button", name="Fit Width", exact=True)
    ).to_have_attribute("aria-pressed", "true")
    page.screenshot(path=ARTIFACTS / "preview-mobile-320.png", full_page=False)
    page.keyboard.press("Escape")
    expect(options).to_be_focused()
    expect(toolbar).not_to_be_visible()
    dialog.get_by_role("button", name="Close Preview", exact=True).click()
    page.get_by_role("button", name="archive.bin", exact=True).dblclick()
    dialog, metadata = file_details_dialog(page, "archive.bin")
    assert metadata["Size"] == "256 B"


def test_preview_error_has_retry_and_keeps_download(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.route(
        "**/api/v1/preview?*",
        lambda route: route.fulfill(
            status=503,
            content_type="application/json",
            body='{"detail":"Preview temporarily unavailable. Try again."}',
        ),
    )
    page.get_by_role("button", name="reports.csv", exact=True).dblclick()
    expect(page.get_by_role("alert")).to_contain_text("temporarily unavailable")
    expect(page.locator("dialog.file-preview.file-details")).to_have_count(0)
    expect(page.locator("#file-details-reason")).to_have_count(0)
    expect(
        page.get_by_role("link", name="Download Original", exact=True)
    ).to_be_visible()
    page.unroute("**/api/v1/preview?*")
    page.get_by_role("button", name="Try again", exact=True).click()
    expect(page.get_by_role("dialog").locator("pre")).to_contain_text("name,value")
    page.get_by_role("button", name="Close Preview", exact=True).click()
    page.route(
        "**/api/v1/preview?*",
        lambda route: route.fulfill(
            status=401,
            content_type="application/json",
            body='{"detail":"Authentication required."}',
        ),
    )
    page.get_by_role("button", name="reports.csv", exact=True).dblclick()
    expect(page.locator("#login-dialog")).to_be_visible()
    expect(page.locator("dialog.file-preview.file-details")).to_have_count(0)
    expect(page.locator("#file-details-reason")).to_have_count(0)


def test_image_and_audio_previews_fill_window(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    for filename, selector in (
        ("sample.png", "img"),
        ("sample.wav", "audio"),
    ):
        page.get_by_role("button", name=filename, exact=True).dblclick()
        dialog = preview_dialog(page)
        content = dialog.locator(selector)
        expect(content).to_be_visible()
        if filename == "sample.png":
            assert content.evaluate("image=>image.complete && image.naturalWidth===16")
        else:
            expect(content).to_have_attribute("controls", "")
        page.keyboard.press("Escape")
        expect(page.locator("dialog.file-preview")).to_have_count(0)


ONE_PIXEL_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAA"
    "AABJRU5ErkJggg=="
)


@pytest.mark.parametrize("stored", [True, False])
def test_audio_shows_its_stored_artwork_or_its_icon(
    server: Server, desktop: tuple[Any, Any], stored: bool
) -> None:
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    row = page.get_by_role("button", name="sample.wav", exact=True)
    expect(row).to_be_visible()
    page.route(
        "**/api/v1/thumbnail?*",
        lambda route: (
            route.fulfill(content_type="image/png", body=ONE_PIXEL_PNG)
            if stored
            else route.fulfill(status=204)
        ),
    )
    with page.expect_response("**/api/v1/thumbnail?*"):
        row.press("Enter")
    card = preview_dialog(page).locator(".audio-card")
    shown = card.locator(".audio-card-artwork" if stored else ".file-icon")
    expect(shown).to_be_visible()
    expect(card.locator(".audio-card-artwork, .file-icon")).to_have_count(1)
    assert shown.bounding_box()["width"] == 72
    page.screenshot(path=ARTIFACTS / f"audio-artwork-{stored}.png")


MARKDOWN_SAMPLE = """# Formats

| Format | Video codec | Audio codec | Where it was checked by hand |
|:--|:-:|--:|---|
| MKV | HEVC | E-AC-3 | A phone, a laptop and a television with a long name |
| MP4 | ~~MPEG-4~~ H.264 | `AAC` | [Everywhere](https://example.test) |

- [x] Tables
- [ ] Pictures
"""


@pytest.mark.parametrize("size", [(1536, 695), (390, 844)])
def test_markdown_shows_tables_and_task_lists_without_widening_the_page(
    server: Server, desktop: tuple[Any, Any], size: tuple[int, int]
) -> None:
    _, page = desktop
    page.set_viewport_size({"width": size[0], "height": size[1]})
    requests: list[str] = []
    page.on("request", lambda request: requests.append(request.url))
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).press("Enter")

    def answer(route: Any) -> None:
        response = route.fetch()
        route.fulfill(
            response=response, json={**response.json(), "text": MARKDOWN_SAMPLE}
        )

    server.control("/document-samples", method="POST")
    page.reload()
    page.route("**/api/v1/preview?*", answer)
    page.get_by_role("button", name="Read me.md", exact=True).press("Enter")
    dialog = preview_dialog(page)
    table = dialog.get_by_role("region", name="Table", exact=True)
    expect(table.get_by_role("columnheader")).to_have_count(4)
    expect(table.get_by_role("cell", name="MPEG-4 H.264")).to_be_visible()
    expect(table.locator("del")).to_have_text("MPEG-4")
    expect(dialog.get_by_role("checkbox", name="Done")).to_be_checked()
    expect(dialog.get_by_role("checkbox", name="To do")).to_be_disabled()
    expect(dialog.locator(".markdown-preview a")).to_have_count(0)
    metrics = table.evaluate("node => [node.scrollWidth, node.clientWidth]")
    if size[0] == 390:
        assert metrics[0] > metrics[1]
        table.focus()
        expect(table).to_be_focused()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not [url for url in requests if "example.test" in url]
    page.screenshot(path=ARTIFACTS / f"markdown-table-{size[0]}.png")


def test_unsupported_details_are_compact_explicit_and_shared_readonly(
    server: Server, desktop: tuple[Any, Any], browser: Any
) -> None:
    _, page = desktop
    downloads: list[str] = []
    page.on("download", lambda download: downloads.append(download.suggested_filename))
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    folder_url = page.url
    filename = "installer-" + "very-long-file-name-" * 5 + "setup.exe"
    primary = page.get_by_role("button", name=filename, exact=True)
    pending: list[Any] = []
    page.route("**/api/v1/preview?*", lambda route: pending.append(route))
    try:
        primary.dblclick()
        checking = page.locator("dialog.file-preview.file-details")
        expect(checking).to_be_visible()
        expect(checking.get_by_role("status")).to_have_text("Checking preview…")
        expect(
            checking.get_by_role("link", name="Download Original", exact=True)
        ).to_be_visible()
        assert downloads == []
        deadline = time.monotonic() + 5
        while not pending and time.monotonic() < deadline:
            page.wait_for_timeout(50)
        assert pending, "The checking shell must be observed before metadata returns"
    finally:
        for route in pending:
            route.continue_()
        page.unroute("**/api/v1/preview?*")
    dialog, metadata = file_details_dialog(page, filename)
    assert "EXE" in metadata["Type"].upper()
    assert metadata["Size"] == "18 B"
    assert downloads == [], (
        "Opening unsupported details must never download automatically"
    )
    page.screenshot(path=ARTIFACTS / "unsupported-desktop.png", full_page=False)
    with page.expect_download() as result:
        dialog.get_by_role("link", name="Download Original", exact=True).click()
    assert result.value.suggested_filename == filename
    assert Path(result.value.path()).read_bytes() == b"Long-name fixture."
    dialog.get_by_role("button", name="Close Preview", exact=True).click()
    expect(page.locator("dialog.file-preview")).to_have_count(0)
    expect(page).to_have_url(folder_url)
    expect(primary).to_be_focused()

    empty = page.get_by_role("button", name="empty.exe", exact=True)
    empty.dblclick()
    _, metadata = file_details_dialog(page, "empty.exe")
    assert metadata["Size"] == "0 B"
    page.keyboard.press("Escape")
    expect(page.locator("dialog.file-preview")).to_have_count(0)
    expect(page).to_have_url(folder_url)
    expect(empty).to_be_focused()
    primary.dblclick()
    file_details_dialog(page, filename)
    page.go_back()
    expect(page.locator("dialog.file-preview")).to_have_count(0)
    expect(page).to_have_url(folder_url)
    expect(primary).to_be_focused()
    assert downloads == [filename]

    preview_path = server.control()["seed"]["preview_folder"]
    response = page.request.post(
        server.url + "/api/v1/shares",
        data={"path": preview_path, "expires_in_days": 7},
    )
    assert response.ok
    share = response.json()
    public_context = browser.new_context(viewport={"width": 1440, "height": 960})
    mobile_context = browser.new_context(
        viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
    )
    extra_errors: list[str] = []
    try:
        public = public_context.new_page()
        public.on("pageerror", lambda error: extra_errors.append(str(error)))
        public_downloads: list[str] = []
        public.on(
            "download",
            lambda download: public_downloads.append(download.suggested_filename),
        )
        public.goto(
            server.url
            + "/?path=/share_"
            + preview_path.lstrip("/")
            + "&auth="
            + share["auth"]
        )
        public_primary = public.get_by_role("button", name="setup.exe", exact=True)
        public_primary.dblclick()
        public_dialog, _ = file_details_dialog(public, "setup.exe")
        assert public_downloads == []
        expect(public.locator(".item-actions summary:not([hidden])")).to_have_count(0)
        expect(public.locator(".action-menu:popover-open")).to_have_count(0)
        expect(
            public_dialog.get_by_role("button", name="Upload Files", exact=True)
        ).to_have_count(0)
        with public.expect_download() as result:
            public_dialog.get_by_role(
                "link", name="Download Original", exact=True
            ).click()
        assert Path(result.value.path()).read_bytes() == (
            b"Synthetic fixture bytes; never an executable."
        )
        public_dialog.get_by_role("button", name="Close Preview", exact=True).click()
        expect(public_primary).to_be_focused()

        mobile = mobile_context.new_page()
        mobile.on("pageerror", lambda error: extra_errors.append(str(error)))
        mobile_downloads: list[str] = []
        mobile.on(
            "download",
            lambda download: mobile_downloads.append(download.suggested_filename),
        )
        login(mobile, server.url)
        folder = mobile.get_by_role("button", name="Preview samples", exact=True)
        folder.tap()
        mobile_primary = mobile.get_by_role("button", name=filename, exact=True)
        mobile_primary.tap()
        mobile_dialog, _ = file_details_dialog(mobile, filename)
        assert mobile_downloads == []
        mobile.screenshot(path=ARTIFACTS / "unsupported-mobile.png", full_page=False)
        mobile.set_viewport_size({"width": 320, "height": 740})
        file_details_dialog(mobile, filename)
        mobile_dialog.get_by_role("button", name="Close Preview", exact=True).tap()
        expect(mobile.locator("dialog.file-preview")).to_have_count(0)
        expect(mobile_primary).to_be_focused()
    finally:
        public_context.close()
        mobile_context.close()
    assert extra_errors == []

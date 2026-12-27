"""Continuous PDF virtualization, loading themes, retries, and low-zoom."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.support.browser_fixtures import Server, expect, login, preview_dialog
from tests.support.browser_helpers import (
    assert_pdf_canvas_budget,
    assert_rendered_pdf_page,
)

pytestmark = pytest.mark.e2e
pytest_plugins = ("tests.support.browser_fixtures",)


def test_continuous_pdf_virtualizes_canvases_and_keeps_all_pages_reachable(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="long.pdf", exact=True).dblclick()
    dialog = preview_dialog(page)
    scroll = dialog.locator(".pdf-scroll")
    assert_rendered_pdf_page(page, "long.pdf", 1)
    assert_pdf_canvas_budget(dialog)
    scroll.evaluate(
        "element=>element.scrollTop=(element.scrollHeight-element.clientHeight)/2"
    )
    middle = page.locator(
        '.pdf-page[data-page-number="6"] canvas, .pdf-page[data-page-number="7"] canvas'
    ).first
    expect(middle).to_be_visible()
    expect(middle).to_be_in_viewport()
    assert_pdf_canvas_budget(dialog)
    scroll.evaluate("element=>element.scrollTop=element.scrollHeight")
    assert_rendered_pdf_page(page, "long.pdf", 12)
    expect(
        dialog.locator('.pdf-page[data-page-number="12"] .pdf-text-layer')
    ).to_contain_text("TGDrive PDF preview page 12")
    assert_pdf_canvas_budget(dialog)
    expect(page.get_by_role("img", name="long.pdf, page 1", exact=True)).to_have_count(
        0
    )
    scroll.evaluate("element=>element.scrollTop=0")
    assert_rendered_pdf_page(page, "long.pdf", 1)
    assert_pdf_canvas_budget(dialog)


@pytest.mark.parametrize(
    "theme, stage, placeholder",
    [
        ("dark", "rgb(22, 24, 28)", "rgb(23, 29, 38)"),
        ("light", "rgb(233, 236, 240)", "rgb(246, 248, 252)"),
    ],
)
def test_pdf_loading_surfaces_follow_theme_until_paper_has_rendered(
    server: Server,
    desktop: tuple[Any, Any],
    theme: str,
    stage: str,
    placeholder: str,
) -> None:
    _, page = desktop
    page.emulate_media(color_scheme="dark" if theme == "dark" else "light")
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()

    page.evaluate("""() => {
        window.pdfPlaceholders = [];
        const observer = new MutationObserver(() => {
            const page = document.querySelector('.pdf-page[aria-busy=true]');
            if (!page) return;
            const canvas = page.querySelector('canvas');
            window.pdfPlaceholders.push({
                background: getComputedStyle(page).backgroundColor,
                canvasHidden: getComputedStyle(canvas).display === 'none',
            });
        });
        observer.observe(document.body, {
            childList: true, attributes: true, subtree: true,
        });
    }""")
    held = []
    pattern = "**/assets/PdfPreview-*.js"
    page.route(pattern, lambda route: held.append(route))
    with page.expect_request(pattern):
        page.get_by_role("button", name="sample.pdf", exact=True).dblclick()
    dialog = preview_dialog(page)
    expect(dialog.get_by_text("Loading PDF viewer…")).to_be_visible()
    expect(dialog.locator(".preview-surface-pdf")).to_have_css(
        "background-color", stage
    )
    assert len(held) == 1
    held[0].continue_()

    assert_rendered_pdf_page(page, "sample.pdf", 1)
    assert {
        "background": placeholder,
        "canvasHidden": True,
    } in page.evaluate("window.pdfPlaceholders")
    expect(dialog.get_by_role("img", name="sample.pdf, page 1")).to_have_css(
        "background-color", "rgb(255, 255, 255)"
    )


def test_pdf_chunk_failure_keeps_preview_controls_and_can_reload(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    blocked: list[str] = []
    failures: list[tuple[str, str | None]] = []

    def block_pdf_chunk(route: Any) -> None:
        blocked.append(route.request.url)
        route.abort("failed")

    page.on(
        "requestfailed",
        lambda request: failures.append((request.url, request.failure)),
    )
    pattern = "**/assets/PdfPreview-*.js"
    page.route(pattern, block_pdf_chunk)
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    primary = page.get_by_role("button", name="sample.pdf", exact=True)
    primary.dblclick()
    dialog = preview_dialog(page)
    page.set_viewport_size({"width": 320, "height": 240})
    retry = dialog.get_by_role("button", name="Try Again", exact=True)
    expect(retry).to_be_in_viewport(ratio=1)
    # A reload ends device uploads, so it is offered only after another try.
    reload_viewer = dialog.get_by_role("button", name="Reload Viewer", exact=True)
    expect(reload_viewer).to_have_count(0)
    retry.click()
    expect(reload_viewer).to_be_in_viewport(ratio=1)
    assert blocked, "The actual lazy PDF JavaScript request must be blocked"
    assert any(url in blocked and failure for url, failure in failures)
    expect(dialog.locator(".pdf-scroll")).to_have_count(0)
    with page.expect_download() as result:
        dialog.get_by_role("link", name="Download Original", exact=True).click()
    assert result.value.suggested_filename == "sample.pdf"
    original = Path(result.value.path()).read_bytes()
    assert original.startswith(b"%PDF-1.4") and b"/Count 3" in original
    dialog.get_by_role("button", name="Close Preview", exact=True).click()
    expect(page.locator("dialog.file-preview")).to_have_count(0)
    expect(primary).to_be_focused()
    expect(
        page.get_by_role("heading", name="Preview samples", exact=True)
    ).to_be_visible()

    # A browser can remember a failed import. The offered reload must recover it
    # after transport is restored, while retaining the addressed preview.
    primary.dblclick()
    dialog = preview_dialog(page)
    retry.click()
    expect(reload_viewer).to_be_visible()
    page.unroute(pattern, block_pdf_chunk)
    reload_viewer.click()
    preview_dialog(page)
    assert_rendered_pdf_page(page, "sample.pdf", 1)
    page.keyboard.press("Escape")
    expect(page.locator("dialog.file-preview")).to_have_count(0)


def test_pdf_viewer_recovers_from_one_failed_download_without_a_reload(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    blocked: list[str] = []

    def block_once(route: Any) -> None:
        if blocked:
            route.continue_()
            return
        blocked.append(route.request.url)
        route.abort("failed")

    page.route("**/assets/PdfPreview-*.js", block_once)
    login(page, server.url)
    page.evaluate("window.keptPage = true")
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="sample.pdf", exact=True).dblclick()
    assert_rendered_pdf_page(page, "sample.pdf", 1)
    assert blocked
    assert page.evaluate("window.keptPage === true")


def test_low_zoom_tall_pdf_renders_every_intersecting_page(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    page.set_viewport_size({"width": 1440, "height": 2160})
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="long.pdf", exact=True).dblclick()
    dialog = preview_dialog(page)
    assert_rendered_pdf_page(page, "long.pdf", 1)
    zoom = dialog.get_by_label("PDF zoom", exact=True)
    for _ in range(20):
        if zoom.inner_text() == "25%":
            break
        dialog.get_by_role("button", name="Zoom Out", exact=True).click()
    expect(zoom).to_have_text("25%")
    expect(dialog.get_by_role("button", name="Zoom Out", exact=True)).to_be_disabled()
    scroll = dialog.locator(".pdf-scroll")
    scroll.evaluate("element=>element.scrollTop=0")
    layout = scroll.evaluate("""element => {
      const bounds=element.getBoundingClientRect();
      return {top:bounds.top,bottom:bounds.bottom,
        pages:[...element.querySelectorAll('.pdf-page')].map(page=>{
          const rect=page.getBoundingClientRect();
          return {number:Number(page.dataset.pageNumber),
            top:rect.top,height:rect.height};
        }).sort((a,b)=>a.number-b.number)};
    }""")
    frames = layout["pages"]
    assert len(frames) >= 2
    # The fixture's twelve pages have identical portrait dimensions. Deriving
    # pitch from any two mounted cards detects omitted visible pages even if a
    # broken virtualizer only mounts a five-page slice around the viewport center.
    first, second = frames[:2]
    pitch = (second["top"] - first["top"]) / (second["number"] - first["number"])
    top = first["top"] - (first["number"] - 1) * pitch
    visible = [
        number
        for number in range(1, 13)
        if top + (number - 1) * pitch < layout["bottom"]
        and top + (number - 1) * pitch + first["height"] > layout["top"]
    ]
    assert len(visible) > 5, "This viewport must exercise more than five visible pages"
    assert set(visible) <= {frame["number"] for frame in frames}
    for number in visible:
        canvas = page.get_by_role("img", name=f"long.pdf, page {number}", exact=True)
        expect(canvas).to_be_visible(timeout=20000)
        expect(canvas).to_be_in_viewport()
        assert canvas.evaluate("element=>element.width>0 && element.height>0")
    assert_pdf_canvas_budget(dialog, max_canvases=None)
    expect(dialog.locator(".pdf-page")).to_have_count(len(frames))

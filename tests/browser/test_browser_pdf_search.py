"""Find text in a PDF, follow its outline and zoom it with two fingers."""

from __future__ import annotations

import pytest

from tests.support.browser_fixtures import (
    ARTIFACTS,
    Server,
    expect,
    login,
    preview_dialog,
)
from tests.support.browser_fixtures import browser as browser_fixture
from tests.support.browser_fixtures import desktop as desktop_fixture
from tests.support.browser_fixtures import server as server_fixture

pytestmark = pytest.mark.e2e
browser, desktop, server = browser_fixture, desktop_fixture, server_fixture

CURRENT = "mark.pdf-match-current"


def open_pdf(page, server: Server, name: str):
    server.control("/pdf/features", method="POST")
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name=name, exact=True).dblclick()
    dialog = preview_dialog(page)
    expect(dialog.get_by_role("button", name="Find in PDF", exact=True)).to_be_enabled()
    expect(dialog.locator('[data-page-number="1"] canvas')).to_be_visible()
    return dialog


@pytest.mark.parametrize(
    "width,height,theme",
    [
        (1536, 695, "light"),
        (820, 1180, "dark"),
        (390, 844, "dark"),
        (320, 640, "light"),
    ],
)
def test_search_moves_between_matches_of_a_long_pdf(
    server: Server, desktop, width, height, theme
):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": height})
    page.add_init_script(f"localStorage.setItem('tgdrive.appearance', '{theme}')")
    dialog = open_pdf(page, server, "chapters.pdf")
    pages = dialog.locator(".pdf-scroll")
    before = pages.bounding_box()
    pages.focus()
    page.keyboard.press("Control+f")
    field = dialog.get_by_role("textbox", name="Find in PDF", exact=True)
    expect(field).to_be_focused()
    # The search lies over the pages and does not move them.
    assert pages.bounding_box() == before

    status = dialog.locator(".pdf-find [role=status]")
    field.fill("PAGE  99")
    # Pages 99 and 990 to 999, in all 1,000 pages.
    expect(status).to_have_text("1 of 11", timeout=20000)
    if width == 1536:
        expect(dialog.get_by_label("Page", exact=True)).to_have_value("99")
    expect(dialog.locator(CURRENT)).to_have_text("page 99")
    expect(dialog.locator(CURRENT)).to_be_in_viewport()
    page.screenshot(path=ARTIFACTS / f"pdf-search-{width}-{theme}.png")

    field.press("Enter")
    expect(status).to_have_text("2 of 11")
    expect(dialog.locator(CURRENT)).to_have_text("page 99")
    expect(dialog.locator(f'[data-page-number="990"] {CURRENT}')).to_be_visible()
    expect(dialog.locator(CURRENT)).to_be_in_viewport()
    field.press("Shift+Enter")
    dialog.get_by_role("button", name="Previous match", exact=True).click()
    expect(status).to_have_text("11 of 11")
    dialog.get_by_role("button", name="Next match", exact=True).click()
    expect(status).to_have_text("1 of 11")
    # Far pages are not kept on the page, however long the search was.
    assert dialog.locator(".pdf-page").count() <= 8

    field.fill("no such words")
    expect(status).to_have_text("No matches", timeout=20000)
    expect(dialog.locator(".pdf-text-layer mark")).to_have_count(0)
    field.press("Escape")
    expect(field).to_have_count(0)
    expect(dialog).to_be_visible()
    expect(pages).to_be_focused()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    controls = dialog.locator(".pdf-controls").evaluate("""area => {
      const boxes = [...area.querySelectorAll('.icon-button')]
        .filter(button => button.checkVisibility())
        .map(button => button.getBoundingClientRect());
      return boxes.every((a, i) => a.left >= 0 && a.right <= innerWidth &&
        boxes.slice(i + 1).every(b => a.right <= b.left + 1 || b.right <= a.left + 1
          || a.bottom <= b.top || b.bottom <= a.top));
    }""")
    assert controls
    page.keyboard.press("Escape")
    expect(dialog).not_to_be_visible()


def test_outline_leads_to_its_sections_by_keyboard(server: Server, desktop):
    _, page = desktop
    page.set_viewport_size({"width": 1536, "height": 695})
    dialog = open_pdf(page, server, "chapters.pdf")
    trigger = dialog.get_by_role("button", name="Outline", exact=True)
    trigger.focus()
    trigger.press("Enter")
    outline = dialog.get_by_role("navigation", name="Outline", exact=True)
    expect(outline).to_be_visible()
    section = outline.get_by_role("button", name="Middle section", exact=True)
    expect(section).to_have_count(0)
    toggle = outline.get_by_role("button", name="Sections of Part one", exact=True)
    toggle.press("Enter")
    expect(toggle).to_have_attribute("aria-expanded", "true")
    page.screenshot(path=ARTIFACTS / "pdf-outline.png")
    toggle.press("ArrowDown")
    expect(section).to_be_focused()
    section.press("Enter")
    expect(outline).not_to_be_visible()
    expect(dialog.get_by_label("Page", exact=True)).to_have_value("501")
    # The section begins in the middle of its page.
    offset = dialog.locator('[data-page-number="501"]').evaluate(
        "page => (page.parentElement.parentElement.getBoundingClientRect().top - "
        "page.getBoundingClientRect().top) / page.getBoundingClientRect().height"
    )
    assert offset == pytest.approx(0.5, abs=0.02)
    trigger.press("Enter")
    page.keyboard.press("Escape")
    expect(outline).not_to_be_visible()
    expect(dialog).to_be_visible()


def test_a_pdf_without_an_outline_has_no_outline_button(server: Server, desktop):
    _, page = desktop
    dialog = open_pdf(page, server, "long.pdf")
    expect(dialog.locator('[data-page-number="2"] canvas')).to_be_visible()
    expect(dialog.get_by_role("button", name="Outline", exact=True)).to_have_count(0)


def test_two_fingers_zoom_around_the_place_between_them(server: Server, browser):
    context = browser.new_context(
        viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
    )
    try:
        page = context.new_page()
        dialog = open_pdf(page, server, "chapters.pdf")
        zoom = dialog.get_by_role("status", name="PDF zoom")
        before = int(zoom.inner_text().rstrip("%"))
        text = dialog.locator('[data-page-number="1"] .pdf-text-layer span').first
        expect(text).to_be_visible()
        box = text.bounding_box()
        assert box is not None
        x, y = box["x"] + 40, box["y"] + box["height"] / 2
        inside = (x - box["x"]) / box["width"]
        touch = context.new_cdp_session(page)

        def fingers(kind, distance):
            points = (
                []
                if kind == "touchEnd"
                else [
                    {"x": x, "y": y - distance, "id": 0},
                    {"x": x, "y": y + distance, "id": 1},
                ]
            )
            touch.send(
                "Input.dispatchTouchEvent", {"type": kind, "touchPoints": points}
            )

        fingers("touchStart", 30)
        for distance in (35, 45, 60):
            fingers("touchMove", distance)
        fingers("touchEnd", 0)
        expect(zoom).not_to_have_text(f"{before}%")
        assert int(zoom.inner_text().rstrip("%")) == pytest.approx(before * 2, abs=1)
        # The same word is still between the fingers, at double the size.
        expect(text).to_be_visible()
        after = text.bounding_box()
        assert after is not None
        assert after["width"] == pytest.approx(box["width"] * 2, rel=0.03)
        assert after["x"] + after["width"] * inside == pytest.approx(x, abs=4)
        assert after["y"] + after["height"] / 2 == pytest.approx(y, abs=4)
        assert page.evaluate("visualViewport.scale") == 1
    finally:
        context.close()

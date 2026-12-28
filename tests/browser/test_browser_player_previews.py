"""Stored Storyboard pictures on the seek bar and chapter cards."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

import pytest

from tests.browser.test_browser_player_settings import open_video
from tests.support.browser_fixtures import ARTIFACTS, Server, expect, login
from tests.support.browser_fixtures import browser as browser_fixture
from tests.support.browser_fixtures import desktop as desktop_fixture
from tests.support.browser_fixtures import server as server_fixture
from tests.support.browser_helpers import fixture_nodes

pytestmark = pytest.mark.e2e
browser, desktop, server = browser_fixture, desktop_fixture, server_fixture

COLORS: tuple[str, ...] = ("red", "lime", "blue", "yellow", "magenta")
HEADERS = {
    "Content-Type": "image/jpeg",
    "X-Storyboard-Cols": "5",
    "X-Storyboard-Rows": "1",
    "X-Storyboard-Count": "5",
    "X-Storyboard-Interval-Sec": "1.0",
    "X-Storyboard-Tile-W": "240",
    "X-Storyboard-Tile-H": "150",
}
ROUTE = "**/api/v1/storyboard?*"
NOTHING_DECODED = """el => !el.player.thumbnailBindings &&
    !el.player.thumbnailRenderer && !el.player.thumbnailSource"""


def _ffmpeg(*arguments: str, data: bytes | None = None) -> bytes:
    return subprocess.run(  # noqa: S603 - fixed test media commands
        ["ffmpeg", "-v", "error", *arguments],  # noqa: S607
        input=data,
        capture_output=True,
        check=True,
        timeout=30,
    ).stdout


@pytest.fixture(scope="module")
def sheet() -> bytes:
    """One row of five plain pictures."""
    inputs = [
        value
        for color in COLORS
        for value in ("-f", "lavfi", "-i", f"color={color}:s=240x150:d=1")
    ]
    output = ["-frames:v", "1", "-q:v", "2", "-f", "image2pipe", "-c:v", "mjpeg", "-"]
    return _ffmpeg(*inputs, "-filter_complex", "hstack=inputs=5", *output)


def _shown_color(locator: Any) -> str:
    raw = _ffmpeg(
        *("-f", "image2pipe", "-c:v", "png", "-i", "-"),
        *("-vf", "crop=2:2:in_w/2:in_h/3", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"),
        data=locator.screenshot(animations="disabled"),
    )
    return "".join("1" if channel > 120 else "0" for channel in raw[:3])


BITS: dict[str, str] = dict(
    zip(COLORS, ("100", "010", "001", "110", "101"), strict=True)
)


def _storyboard(page: Any, answer: Callable[[Any], None]) -> list[str]:
    requests: list[str] = []

    def route(call: Any) -> None:
        requests.append(call.request.url)
        answer(call)

    page.route(ROUTE, route)
    return requests


def _count_video_reads(page: Any) -> list[str]:
    page.wait_for_function("""() => document.querySelector('movi-player')
        ?.player.getSource().isFullyCached()""")
    reads: list[str] = []
    page.on(
        "request",
        lambda request: reads.append(request.url) if "/file?" in request.url else None,
    )
    return reads


def _chapters(player: Any, count: int = 5) -> None:
    player.evaluate(
        """(el, count) => {
      el.player.setChapters(Array.from({length: count}, (_, index) => ({
        title: 'Chapter ' + (index + 1), start: index * el.duration / count
      })));
      el.dispatchEvent(new Event('loadedmetadata'));
    }""",
        count,
    )


def _seek_bar(page: Any, player: Any) -> tuple[Any, Any]:
    player.hover()
    page.wait_for_timeout(350)  # Let the native controls finish moving the seek bar.
    progress = player.locator(".movi-progress-bar")
    box = progress.bounding_box()
    assert box
    return progress, box


def _hover(page: Any, player: Any, seconds: float) -> None:
    progress, box = _seek_bar(page, player)
    part = seconds / player.evaluate("el => el.duration")
    progress.hover(position={"x": box["width"] * part, "y": box["height"] / 2})


@pytest.mark.parametrize("size", [(1536, 695), (390, 844)])
def test_hover_and_chapters_show_the_stored_pictures(
    server: Server, desktop: tuple[Any, Any], sheet: bytes, size: tuple[int, int]
) -> None:
    _, page = desktop
    page.set_viewport_size({"width": size[0], "height": size[1]})
    requests = _storyboard(
        page, lambda route: route.fulfill(headers=HEADERS, body=sheet)
    )
    dialog, player = open_video(page, server)
    video_reads = _count_video_reads(page)
    assert requests == []  # Pictures never delay opening.

    _hover(page, player, 2.4)
    tile = player.locator(".movi-thumbnail-tile")
    expect(tile).to_be_visible()
    box = tile.bounding_box()
    assert abs(box["width"] / box["height"] - 1.6) < 0.05, box
    expect(player.locator(".movi-seek-thumbnail")).to_have_css("opacity", "1")
    assert _shown_color(tile) == BITS["blue"]
    expect(player.locator(".movi-seek-time")).to_have_text("00:02")
    page.screenshot(path=ARTIFACTS / f"storyboard-hover-{size[0]}.png")
    page.mouse.move(5, 5)

    _chapters(player)
    player.focus()
    player.press("t")
    panel = player.locator(".movi-timeline-panel")
    cards = panel.locator(".movi-timeline-chapter")
    pictures = panel.locator(".tgdrive-chapter-picture")
    expect(pictures).to_have_count(5)
    expect(cards.first).to_contain_text("Chapter 1")
    for card, color in ((cards.first, "red"), (cards.last, "magenta")):
        card.scroll_into_view_if_needed()
        box = card.bounding_box()
        assert abs(box["width"] / box["height"] - 1.6) < 0.05, box
        assert _shown_color(card.locator(".tgdrive-chapter-picture")) == BITS[color]
    page.screenshot(path=ARTIFACTS / f"storyboard-chapters-{size[0]}.png")
    panel.locator(".movi-timeline-close").click()

    assert len(requests) == 1
    assert video_reads == []
    assert player.evaluate(NOTHING_DECODED)
    dialog.get_by_role("button", name="Close Preview", exact=True).click()


def _drop(route: Any) -> None:
    route.abort("connectionfailed")


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(lambda route: route.fulfill(status=204), id="none"),
        pytest.param(lambda route: route.fulfill(status=503), id="busy"),
        pytest.param(_drop, id="dropped"),
        pytest.param(
            lambda route: route.fulfill(headers=HEADERS, body=b"\xff\xd8\xff"),
            id="damaged",
        ),
    ],
)
def test_without_a_sheet_only_the_time_and_title_are_shown(
    server: Server, desktop: tuple[Any, Any], answer: Callable[[Any], None]
) -> None:
    _, page = desktop
    requests = _storyboard(page, answer)
    _, player = open_video(page, server)
    video_reads = _count_video_reads(page)
    _chapters(player)
    _hover(page, player, 2.4)
    card = player.locator(".movi-seek-thumbnail")
    expect(card.locator(".movi-seek-time")).to_have_text("00:02")
    expect(card.locator(".movi-seek-chapter-title")).to_be_visible()
    page.wait_for_timeout(500)
    for picture in ("tile", "img", "placeholder"):
        expect(card.locator(".movi-thumbnail-" + picture)).to_be_hidden()

    player.focus()
    player.press("t")
    panel = player.locator(".movi-timeline-panel")
    expect(panel.locator(".movi-timeline-chapter")).to_have_count(5)
    expect(panel.get_by_role("button", name="Chapter 2", exact=False)).to_be_visible()
    expect(panel.locator("img, .tgdrive-chapter-picture")).to_have_count(0)
    page.screenshot(path=ARTIFACTS / "chapters-without-pictures.png")
    assert len(requests) == 1
    assert video_reads == []
    assert player.evaluate(NOTHING_DECODED)


def test_the_sheet_follows_playback_and_is_requested_once(
    server: Server, desktop: tuple[Any, Any], sheet: bytes
) -> None:
    _, page = desktop
    requests = _storyboard(
        page, lambda route: route.fulfill(headers=HEADERS, body=sheet)
    )
    _, player = open_video(page, server)
    assert requests == []
    with page.expect_response(ROUTE):
        player.locator("button.movi-play-pause").click()
    player.locator("button.movi-play-pause").click()
    _hover(page, player, 3.4)
    expect(player.locator(".movi-thumbnail-tile")).to_be_visible()
    assert _shown_color(player.locator(".movi-thumbnail-tile")) == BITS["yellow"]
    assert len(requests) == 1


def test_a_resting_pointer_gets_its_picture_and_closing_cancels_the_request(
    server: Server, desktop: tuple[Any, Any], sheet: bytes
) -> None:
    _, page = desktop
    held: list[Any] = []
    _storyboard(page, held.append)
    dialog, player = open_video(page, server)
    _hover(page, player, 0.5)
    expect(player.locator(".movi-seek-time")).to_be_visible()
    page.wait_for_timeout(200)
    expect(player.locator(".movi-thumbnail-tile")).to_be_hidden()
    held.pop().fulfill(headers=HEADERS, body=sheet)
    expect(player.locator(".movi-thumbnail-tile")).to_be_visible()

    dialog.get_by_role("button", name="Close Preview", exact=True).click()
    page.get_by_role("button", name="multitrack.mkv", exact=True).press("Enter")
    page.wait_for_function("() => document.querySelector('movi-player')?.duration > 4")
    _hover(page, player, 0.5)
    page.wait_for_timeout(200)
    assert len(held) == 1
    with page.expect_event(
        "requestfailed", lambda request: "/storyboard?" in request.url
    ):
        dialog.get_by_role("button", name="Close Preview", exact=True).click()


def test_keyboard_touch_and_dragging_work_with_pictures(
    server: Server, desktop: tuple[Any, Any], sheet: bytes
) -> None:
    _, page = desktop
    _storyboard(page, lambda route: route.fulfill(headers=HEADERS, body=sheet))
    _, player = open_video(page, server)
    _chapters(player)
    colors = player.evaluate("""el => {
      const color = part => getComputedStyle(
        el.shadowRoot.querySelector('.movi-progress-' + part)).backgroundColor;
      return {hover: color('hover'), buffer: color('buffer')};
    }""")
    assert colors["hover"] == "rgba(0, 0, 0, 0)"
    assert colors["buffer"] != "rgba(0, 0, 0, 0)"

    player.focus()
    player.press("t")
    panel = player.locator(".movi-timeline-panel")
    expect(panel.locator(".tgdrive-chapter-picture")).to_have_count(5)
    first = panel.get_by_role("button", name="Chapter 1", exact=False)
    second = panel.get_by_role("button", name="Chapter 2", exact=False)
    first.focus()
    first.press("ArrowRight")
    expect(second).to_be_focused()
    second.press("Enter")
    page.wait_for_function("""() => {
      const el = document.querySelector('movi-player');
      return !el.seeking && Math.abs(el.currentTime - el.duration / 5) < .25;
    }""")
    expect(panel).to_be_visible()

    # A drag on the seek bar still works, also while the chapters are open.
    _, box = _seek_bar(page, player)
    middle = box["y"] + box["height"] / 2
    page.mouse.move(box["x"] + box["width"] * 0.8, middle)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] * 0.6, middle)
    page.mouse.up()
    page.wait_for_function("""() => {
      const el = document.querySelector('movi-player');
      return !el.seeking && Math.abs(el.currentTime - el.duration * .6) < .25;
    }""")
    assert player.evaluate("el => el.paused")
    panel.locator(".movi-timeline-close").click()
    expect(panel).not_to_be_visible()


@pytest.mark.parametrize("page_name", ["share", "embed"])
def test_visitors_get_the_same_pictures_with_their_link(
    server: Server,
    desktop: tuple[Any, Any],
    browser: Any,
    sheet: bytes,
    page_name: str,
) -> None:
    _, owner = desktop
    login(owner, server.url)
    folder = server.control()["seed"]["preview_folder"]
    video = next(
        node
        for node in fixture_nodes(owner, server, folder)
        if node["name"] == "multitrack.mkv"
    )
    shared = page_name == "share"
    path = folder if shared else "/" + video["id"]
    created = owner.request.post(server.url + "/api/v1/shares", data={"path": path})
    assert created.ok, created.text()
    auth = created.json()["auth"]
    opened = "/share_" + folder.rsplit("/", 1)[-1] if shared else path
    address = ("/?" if shared else "/embed?") + urlencode(
        {"path": opened, "auth": auth}
    )
    context = browser.new_context(viewport={"width": 1440, "height": 960})
    try:
        page = context.new_page()
        page.set_default_timeout(10000)
        requests = _storyboard(
            page, lambda route: route.fulfill(headers=HEADERS, body=sheet)
        )
        page.goto(server.url + address)
        if shared:
            page.get_by_role("button", name="multitrack.mkv", exact=True).dblclick()
        player = page.locator("movi-player")
        page.wait_for_function(
            "() => document.querySelector('movi-player')?.duration > 4"
        )
        _hover(page, player, 2.4)
        expect(player.locator(".movi-thumbnail-tile")).to_be_visible()
        assert len(requests) == 1
        assert urlencode({"auth": auth}) in requests[0]
        # The real route applies the link's access checks.
        page.unroute(ROUTE)
        assert page.request.get(requests[0]).status == 204
        assert page.request.get(requests[0].replace(auth, "x" * 32)).status == 403
    finally:
        context.close()


def test_the_waiting_message_makes_room_for_the_seek_picture(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    held: list[Any] = []
    page.route("**/file?*", held.append)
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="movtext-subtitles.mp4", exact=True).dblclick()
    message = page.locator(".advanced-state-buffering")
    expect(message).to_be_visible()
    expect(message).to_have_css("opacity", "1")
    bar = page.locator("movi-player .movi-progress-bar")
    bar.dispatch_event("pointermove", {"bubbles": True, "composed": True})
    expect(message).to_have_css("opacity", "0")
    page.locator("movi-player .movi-play-pause").first.dispatch_event(
        "pointermove", {"bubbles": True, "composed": True}
    )
    expect(message).to_have_css("opacity", "1")
    page.unroute_all(behavior="ignoreErrors")

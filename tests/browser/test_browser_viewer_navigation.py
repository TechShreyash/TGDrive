"""Zoom, next and previous file, resumed audio and code colours in the viewer."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlencode

import pytest

from tests.support.browser_fixtures import (
    ARTIFACTS,
    Server,
    expect,
    login,
    preview_dialog,
)
from tests.support.browser_helpers import set_appearance

pytestmark = pytest.mark.e2e
pytest_plugins = ("tests.support.browser_fixtures",)


def open_samples(page: Any, server: Server) -> tuple[str, list[str]]:
    """Open the folder. Returns its path and its files as they are listed."""
    path = server.control("/viewer-samples", method="POST")["path"]
    login(page, server.url)
    folder = page.get_by_role("button", name="Viewer samples", exact=True)
    folder.press("Enter")
    expect(page.get_by_role("button", name="Wide.png", exact=True)).to_be_visible()
    return path, listed_files(page)


def listed_files(page: Any) -> list[str]:
    names = page.locator(".item-name-button").all_inner_texts()
    files = [name.strip() for name in names if "." in name]
    assert len(files) == 5
    return files


def open_file(page: Any, name: str) -> Any:
    page.get_by_role("button", name=name, exact=True).press("Enter")
    return page.locator("dialog.file-preview")


def expect_title(page: Any, name: str) -> None:
    title = page.locator("dialog.file-preview #preview-title")
    expect(title).to_have_text(name)


def zoom_level(dialog: Any) -> Any:
    return dialog.locator(".image-zoom-level")


def wait_for_picture(page: Any, width: int) -> None:
    page.wait_for_function(
        "width => document.querySelector('.image-stage img')?.naturalWidth === width",
        arg=width,
    )


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_image_zooms_and_moves_with_mouse_and_keyboard(
    server: Server, desktop: tuple[Any, Any], theme: str
) -> None:
    _, page = desktop
    page.set_viewport_size({"width": 1536, "height": 695})
    open_samples(page, server)
    set_appearance(page, theme)
    dialog = open_file(page, "Wide.png")
    wait_for_picture(page, 1600)
    stage = dialog.locator(".image-stage")
    image = dialog.get_by_role("img", name="Wide.png", exact=True)
    level = zoom_level(dialog)
    expect(level).to_have_text(re.compile(r"^\d+%$"))
    fitted = image.bounding_box()
    room = stage.bounding_box()
    assert fitted["height"] <= room["height"] - 40
    assert level.inner_text() == f"{round(fitted['width'] / 16)}%"
    out = dialog.get_by_role("button", name="Zoom out", exact=True)
    expect(out).to_have_attribute("aria-disabled", "true")
    page.screenshot(path=ARTIFACTS / f"image-fit-{theme}.png")

    dialog.get_by_role("button", name="Zoom in", exact=True).click()
    assert image.bounding_box()["width"] == pytest.approx(fitted["width"] * 1.5, abs=2)
    page.keyboard.press("0")
    assert image.bounding_box() == fitted
    page.keyboard.press("+")
    page.keyboard.press("-")
    expect(out).to_have_attribute("aria-disabled", "true")

    # A double click shows the picture's own pixels around the pointer.
    middle = (room["x"] + room["width"] / 2, room["y"] + room["height"] / 2)
    page.mouse.dblclick(*middle)
    expect(level).to_have_text("100%")
    assert image.bounding_box()["width"] == pytest.approx(1600, abs=1)
    before = image.bounding_box()
    page.mouse.move(*middle)
    page.mouse.down()
    page.mouse.move(middle[0] - 20, middle[1] - 50, steps=4)
    page.mouse.up()
    assert image.bounding_box()["y"] == pytest.approx(before["y"] - 50, abs=1)
    # Zoomed, the arrows move the picture and do not open another file.
    page.keyboard.press("ArrowDown")
    assert image.bounding_box()["y"] < before["y"] - 100
    page.keyboard.press("ArrowRight")
    expect_title(page, "Wide.png")
    page.screenshot(path=ARTIFACTS / f"image-zoom-{theme}.png")

    page.mouse.wheel(0, -200)
    expect(level).not_to_have_text("100%")
    dialog.get_by_role("button", name="Fit image", exact=True).click()
    assert image.bounding_box() == fitted
    # Turning a phone, or resizing the window, keeps the picture fitted.
    page.set_viewport_size({"width": 1000, "height": 500})
    page.wait_for_function(
        """() => {
          const image = document.querySelector('.image-stage img');
          const stage = document.querySelector('.image-stage');
          return image.offsetHeight <= stage.clientHeight - 40;
        }"""
    )


def test_a_small_image_is_never_enlarged_by_itself(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).press("Enter")
    dialog = open_file(page, "sample.png")
    wait_for_picture(page, 16)
    expect(zoom_level(dialog)).to_have_text("100%")
    expect(dialog.locator(".image-stage img")).to_have_css("object-fit", "scale-down")


def test_next_and_previous_file_follow_the_listing(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    _, files = open_samples(page, server)
    folder_url = page.url
    dialog = open_file(page, files[0])
    expect_title(page, files[0])
    before = page.evaluate("history.length")
    next_file = dialog.get_by_role("button", name="Next file", exact=True)
    previous = dialog.get_by_role("button", name="Previous file", exact=True)
    expect(previous).to_have_attribute("aria-disabled", "true")
    previous.press("Enter")
    expect_title(page, files[0])
    for name in files[1:]:
        # The pressed button keeps the focus, so Enter goes on.
        next_file.press("Enter")
        expect_title(page, name)
        expect(next_file).to_be_focused()
    expect(next_file).to_have_attribute("aria-disabled", "true")
    next_file.press("Enter")
    expect_title(page, files[-1])
    assert page.evaluate("history.length") == before

    page.keyboard.press("ArrowLeft")
    expect_title(page, files[-2])
    assert "preview=" in page.url
    page.reload()
    expect_title(page, files[-2])
    page.keyboard.press("ArrowLeft")
    expect_title(page, files[-3])
    page.go_back()
    expect(dialog).to_have_count(0)
    expect(page).to_have_url(folder_url)
    shown = page.get_by_role("button", name=files[-3], exact=True)
    expect(shown).to_be_focused()
    expect(shown).to_be_in_viewport()

    # Escape returns to the file on screen as well.
    dialog = open_file(page, files[0])
    page.keyboard.press("ArrowRight")
    expect_title(page, files[1])
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(page.get_by_role("button", name=files[1], exact=True)).to_be_focused()


def test_next_file_follows_the_chosen_order_and_filter(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    _, files = open_samples(page, server)
    files.sort(key=str.lower)
    page.get_by_role("columnheader").get_by_role(
        "button", name=re.compile("Name")
    ).click()
    expect(page.locator(".item-name-button")).to_have_text(["Nested", *files])
    open_file(page, files[0])
    for name in files[1:]:
        page.keyboard.press("ArrowRight")
        expect_title(page, name)


def test_fullscreen_stays_while_going_through_pictures(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    _, files = open_samples(page, server)
    pictures = [name for name in files if name.endswith(".png")]
    dialog = open_file(page, pictures[0])
    dialog.get_by_role("button", name="Enter Fullscreen", exact=True).click()
    page.get_by_role("button", name="Hide Toolbar", exact=True).click()
    expect(page.locator(".preview-image-bar")).to_be_hidden()
    for name in files[files.index(pictures[0]) + 1 : files.index(pictures[1]) + 1]:
        page.keyboard.press("ArrowRight")
        expect_title(page, name)
    expect(page.locator(".preview-fullscreen-surface:fullscreen")).to_be_visible()
    expect(page.locator(".preview-header")).to_be_hidden()
    page.keyboard.press("Escape")
    page.wait_for_function("!document.fullscreenElement")
    expect(page.locator(".preview-header")).to_be_visible()


def touch(cdp: Any, kind: str, *points: tuple[float, float]) -> None:
    cdp.send(
        "Input.dispatchTouchEvent",
        {
            "type": kind,
            "touchPoints": [
                {"x": x, "y": y, "id": index} for index, (x, y) in enumerate(points)
            ],
        },
    )


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_visitor_swipes_pinches_and_taps_pictures_on_a_phone(
    server: Server, desktop: tuple[Any, Any], browser: Any, theme: str
) -> None:
    _, owner = desktop
    path, _ = open_samples(owner, server)
    share = owner.request.post(server.url + "/api/v1/shares", data={"path": path})
    assert share.ok, share.text()
    query = {"path": "/share_" + path.strip("/"), "auth": share.json()["auth"]}
    with browser.new_context(
        viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
    ) as context:
        page = context.new_page()
        page.add_init_script(f"localStorage.setItem('tgdrive.appearance','{theme}')")
        page.goto(server.url + "/?" + urlencode(query))
        expect(page.get_by_role("button", name="Wide.png", exact=True)).to_be_visible()
        files = listed_files(page)
        pictures = [name for name in files if name.endswith(".png")]
        dialog = open_file(page, pictures[0])
        stage = dialog.locator(".image-stage")
        level = zoom_level(dialog)
        expect(level).to_have_text(re.compile(r"^\d+%$"))
        fitted = level.inner_text()
        for name in ("Previous file", "Next file", "Zoom in", "Fit image"):
            box = dialog.get_by_role("button", name=name, exact=True).bounding_box()
            assert box["width"] >= 44 and box["height"] >= 44
            assert box["x"] >= 0 and box["x"] + box["width"] <= 390
            assert box["y"] + box["height"] <= 844
        page.screenshot(path=ARTIFACTS / f"image-phone-{theme}.png")

        box = stage.bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        cdp = context.new_cdp_session(page)
        touch(cdp, "touchStart", (x - 40, y), (x + 40, y))
        touch(cdp, "touchMove", (x - 80, y), (x + 80, y))
        touch(cdp, "touchMove", (x - 120, y), (x + 120, y))
        touch(cdp, "touchEnd")
        expect(level).not_to_have_text(fitted)
        # The page itself stays as it is.
        assert page.evaluate("visualViewport.scale") == 1
        page.touchscreen.tap(x, y)
        page.touchscreen.tap(x, y)
        expect(level).to_have_text(fitted)

        place = files.index(pictures[0])
        forward = place + 1 < len(files)
        start, end = (x + 90, x - 90) if forward else (x - 90, x + 90)
        touch(cdp, "touchStart", (start, y))
        touch(cdp, "touchMove", (x, y))
        touch(cdp, "touchMove", (end, y))
        touch(cdp, "touchEnd")
        expect_title(page, files[place + 1 if forward else place - 1])
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_embedded_folder_goes_to_the_next_file(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    path, _ = open_samples(page, server)
    share = page.request.post(server.url + "/api/v1/shares", data={"path": path})
    query = {"path": "/share_" + path.strip("/"), "auth": share.json()["auth"]}
    page.goto(server.url + "/embed?" + urlencode(query))
    rows = page.locator(".embed-items li")
    expect(rows).to_have_count(6)
    names = page.locator(".embed-item").evaluate_all(
        """rows => rows.map(row => row.querySelector(
          ':scope > span:not(.file-icon):not(.embed-item-size)'
        ).textContent).filter(name => name.includes('.'))"""
    )
    rows.filter(has_text=names[0]).locator(".embed-item").press("Enter")
    expect_title(page, names[0])
    page.get_by_role("button", name="Next file", exact=True).click()
    expect_title(page, names[1])
    page.get_by_role("button", name="Close Preview", exact=True).click()
    expect(rows.filter(has_text=names[1]).locator(".embed-item")).to_be_focused()


def seek_audio(page: Any, seconds: float) -> None:
    page.wait_for_function("() => document.querySelector('audio')?.duration > 29")
    page.evaluate(
        """async seconds => {
          const audio = document.querySelector('audio');
          audio.muted = true;
          await audio.play();
          audio.currentTime = seconds;
          await new Promise(done => {
            audio.addEventListener('seeked', done, {once: true});
          });
          audio.pause();
        }""",
        seconds,
    )


def audio_is_at(page: Any, seconds: float) -> None:
    page.wait_for_function(
        """seconds => {
          const audio = document.querySelector('audio');
          return audio?.duration > 0 && Math.abs(audio.currentTime - seconds) < 1;
        }""",
        arg=seconds,
    )


@pytest.mark.parametrize("role", ["owner", "visitor"])
def test_audio_resumes_and_starts_over(
    server: Server, desktop: tuple[Any, Any], browser: Any, role: str
) -> None:
    _, page = desktop
    path, _ = open_samples(page, server)
    requests: list[str] = []
    context = None
    if role == "visitor":
        share = page.request.post(server.url + "/api/v1/shares", data={"path": path})
        query = {"path": "/share_" + path.strip("/"), "auth": share.json()["auth"]}
        context = browser.new_context(viewport={"width": 390, "height": 844})
        page = context.new_page()
        page.goto(server.url + "/?" + urlencode(query))
    page.on(
        "request",
        lambda request: (
            requests.append(request.method) if "/progress" in request.url else None
        ),
    )
    try:
        dialog = open_file(page, "Talk.wav")
        card = dialog.locator(".audio-card")
        height = card.bounding_box()["height"]
        seek_audio(page, 12)
        if role == "visitor":
            # Where a visitor's position may be saved is known a moment later.
            page.wait_for_function(
                """() => Object.entries(localStorage).some(([key, value]) =>
                  key.startsWith('tgdrive.video.position') && +value > 11)"""
            )
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)

        dialog = open_file(page, "Talk.wav")
        audio_is_at(page, 12)
        expect(card.get_by_text("Resumed at 0:12", exact=True)).to_be_visible()
        assert page.evaluate("document.querySelector('audio').paused")
        assert card.bounding_box()["height"] == height, "The card must not grow"
        page.screenshot(path=ARTIFACTS / f"audio-resumed-{role}.png")
        card.get_by_role("button", name="Start over", exact=True).click()
        audio_is_at(page, 0)
        expect(card.get_by_role("button", name="Start over")).to_have_count(0)
        expect(card.locator("audio")).to_be_focused()
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)

        open_file(page, "Talk.wav")
        page.wait_for_function("() => document.querySelector('audio')?.duration > 29")
        audio_is_at(page, 0)
        expect(card.get_by_role("button", name="Start over")).to_have_count(0)
        # A visitor's position never leaves the browser.
        assert bool(requests) == (role == "owner")
    finally:
        if context:
            context.close()


def test_video_starts_over_from_its_saved_position(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).press("Enter")
    dialog = open_file(page, "multitrack.mkv")
    at = """seconds => {
      const player = document.querySelector('movi-player');
      return player?.duration > 4 && !player.seeking
        && Math.abs(player.currentTime - seconds) < 0.1;
    }"""
    page.wait_for_function("() => document.querySelector('movi-player')?.duration > 4")
    page.evaluate("() => document.querySelector('movi-player').play()")
    page.wait_for_function(
        "() => document.querySelector('movi-player').currentTime > 0.1"
    )
    page.evaluate(
        """async () => {
          const player = document.querySelector('movi-player');
          await player.pause();
          await player.player.seek(2.25);
        }"""
    )
    page.wait_for_function(at, arg=2.25)
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)

    dialog = open_file(page, "multitrack.mkv")
    page.wait_for_function(at, arg=2.25)
    expect(dialog.get_by_text("Resumed at 0:02", exact=True)).to_be_visible()
    page.screenshot(path=ARTIFACTS / "video-resumed.png")
    with page.expect_response(
        lambda response: (
            response.request.method == "PUT"
            and "/progress?kind=video" in response.url
            and response.request.post_data_json["position_seconds"] == 0
        )
    ) as saved:
        dialog.get_by_role("button", name="Start over", exact=True).click()
    assert saved.value.ok
    page.wait_for_function(at, arg=0)
    expect(dialog.get_by_role("button", name="Start over")).to_have_count(0)
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    dialog = open_file(page, "multitrack.mkv")
    page.wait_for_function(at, arg=0)
    expect(dialog.get_by_text("Resumed at", exact=False)).to_have_count(0)


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_code_is_coloured_and_stays_text(
    server: Server, desktop: tuple[Any, Any], theme: str
) -> None:
    _, page = desktop
    open_samples(page, server)
    set_appearance(page, theme)
    open_file(page, "program.py")
    dialog = preview_dialog(page)
    code = dialog.locator("pre code")
    expect(code.locator(".code-keyword")).to_have_text(["def", "return"])
    expect(code.locator(".code-comment")).to_have_text("# A note")
    expect(code.locator(".code-string")).to_have_text('"<img src=x onerror=alert(1)>"')
    expect(code.locator("img")).to_have_count(0)
    assert code.inner_text().startswith("# A note\ndef greet(name):\n")
    colours = code.evaluate(
        """node => [...node.querySelectorAll('span')]
          .map(span => getComputedStyle(span).color)"""
    )
    assert len(set(colours)) >= 4
    # Readable on the background of this theme.
    expect(code.locator(".code-string")).to_have_css(
        "color", "rgb(127, 215, 154)" if theme == "dark" else "rgb(10, 107, 53)"
    )
    page.screenshot(path=ARTIFACTS / f"code-{theme}.png")

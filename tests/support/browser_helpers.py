"""Shared UI interaction and assertion helpers for Chromium E2E tests."""

from __future__ import annotations

import contextlib
import os
import re
import time
from pathlib import Path
from typing import Any

import pytest

from tests.support.browser_fixtures import Server, expect

UPLOAD_RECOVERY_RECORDS = """(() => {
    const prefix = 'tgdrive.uploads.v2:';
    const rows = new Map(JSON.parse(localStorage.getItem('tgdrive.uploads.v2') || '[]')
        .map(row => [row.key, row]));
    for (const key of Object.keys(localStorage)) {
        if (!key.startsWith(prefix)) continue;
        const row = JSON.parse(localStorage.getItem(key));
        if (row === null) rows.delete(key.slice(prefix.length));
        else rows.set(key.slice(prefix.length), row);
    }
    return [...rows.values()];
})()"""


def available_processors() -> float:
    """Processors that these tests may use, with the limit of a container."""
    count = float(os.process_cpu_count() or 1)
    with contextlib.suppress(OSError, ValueError):
        # "max" as the first number means no limit.
        quota, period = Path("/sys/fs/cgroup/cpu.max").read_text().split()
        count = min(count, int(quota) / int(period))
    return count


def start_sound_clock(page: Any) -> None:
    """Run a sound output of the test's own, which the player never pauses."""
    page.evaluate("""async () => {
        const context = new AudioContext();
        await context.resume();
        window.soundClock = {
            context, sound: context.currentTime, wall: performance.now(),
        };
    }""")


def skip_if_sound_is_late(page: Any) -> None:
    """Skip when this machine cannot play any sound in real time during the video.

    Without a graphics card and with two processors, drawing the pictures leaves the
    browser's sound output at about 75% of real time, so sound and picture cannot be
    compared. With four processors it is 100%. The measured output is separate from
    the player, so a player that holds or loses its sound still fails the test.
    """
    speed = page.evaluate("""() => {
        const { context, sound, wall } = window.soundClock;
        return (context.currentTime - sound) * 1000 / (performance.now() - wall);
    }""")
    if speed < 0.95:
        pytest.skip(f"This machine plays sound at only {speed:.0%} of real time")


def open_admin(page: Any) -> None:
    sidebar = page.locator(".sidebar")
    if sidebar.get_attribute("inert") is not None:
        page.get_by_role("button", name="Toggle Navigation", exact=True).click()
    tools = sidebar.get_by_role("button", name="Tools and settings", exact=True)
    expect(tools).to_be_visible()
    if tools.get_attribute("aria-expanded") == "false":
        tools.click()


def upload(page: Any, names: list[str], *, add: bool = False) -> None:
    page.locator("#new-button:visible, #compact-new-button:visible").click()
    button = page.locator("#file-upload-action")
    with page.expect_file_chooser() as chooser:
        button.click()
    chooser.value.set_files(
        [
            {
                "name": name,
                "mimeType": "application/octet-stream",
                "buffer": b"x" * 65536,
            }
            for name in names
        ]
    )


def cancel_all(page: Any) -> None:
    page.get_by_role("button", name="Cancel All", exact=True).click()
    page.get_by_role("dialog", name="Cancel All Uploads?", exact=True).get_by_role(
        "button", name="Cancel Uploads", exact=True
    ).click()


def select_folder(page: Any, directory: Path):
    page.locator("#new-button:visible, #compact-new-button:visible").click()
    with page.expect_file_chooser() as chooser:
        page.locator("#folder-upload-action").click()
    chooser.value.set_files(str(directory))
    dialog = page.get_by_role("dialog", name="Upload Folder", exact=True)
    expect(dialog).to_be_visible()
    return dialog


def select_item(page: Any, name: str) -> None:
    checkbox = page.get_by_label("Select " + name, exact=True)
    if not checkbox.count():
        page.get_by_role("button", name="Select", exact=True).click()
    checkbox.check()


def fixture_nodes(page: Any, server: Server, parent: str) -> list[dict[str, Any]]:
    response = page.request.get(
        server.url + "/api/v1/nodes", params={"parent_id": parent, "limit": 500}
    )
    assert response.ok, response.text()
    return response.json()["items"]


def finish_fixture_uploads(page: Any, server: Server, count: int):
    started = server.wait_started(count)
    for item in started:
        server.finish(item["id"])
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        records = server.control()["records"]
        if all(records[item["id"]]["status"] == "completed" for item in started):
            return started
        page.wait_for_timeout(100)
    pytest.fail(f"Fixture uploads did not finish: {server.control()['records']}")


def row(page: Any, filename: str):
    # Ordinary files render directly; folder children mount when their task opens.
    # Open each batch once; avoid toggling an already expanded group.
    expect(page.locator("#transfer-list")).to_be_visible()
    for toggle in page.locator("button.transfer-batch-toggle").all():
        if toggle.get_attribute("aria-expanded") == "false":
            toggle.click()
    return page.locator(".transfer-item").filter(
        has=page.locator(".transfer-item-name", has_text=filename)
    )


def assert_layout(page: Any) -> None:
    # Expanded batches intentionally scroll. Confirm that each file action is
    # reachable, rather than treating a row below the scrollport as covered.
    for control in page.locator(
        "#transfer-dialog .transfer-item-actions button:not(:disabled)"
    ).all():
        control.scroll_into_view_if_needed()
        assert control.evaluate("""button => {
          const rect=button.getBoundingClientRect();
          const hit=document.elementFromPoint(
            rect.left+rect.width/2,rect.top+rect.height/2);
          return hit===button || button.contains(hit);
        }"""), control.get_attribute("aria-label") or control.inner_text()
    metrics = page.evaluate(
        """() => ({
          width: innerWidth,
          scrollWidth: document.documentElement.scrollWidth,
          unnamedButtons: [...document.querySelectorAll('button')].filter(button => {
            const rect = button.getBoundingClientRect();
            return rect.width && rect.height && !button.closest('[hidden]')
              && !button.textContent.trim() && !button.getAttribute('aria-label')
              && !button.getAttribute('aria-labelledby');
          }).length,
          coveredTransferControls: [...document.querySelectorAll(
            '#transfer-dialog button:not(:disabled)'
          )].filter(button => {
            const rect = button.getBoundingClientRect();
            if (!rect.width || !rect.height || button.hidden) return false;
            const x=rect.left+rect.width/2,y=rect.top+rect.height/2;
            if(x<0 || y<0 || x>=innerWidth || y>=innerHeight) return false;
            for(let ancestor=button.parentElement;ancestor;
                ancestor=ancestor.parentElement){
              const style=getComputedStyle(ancestor);
              const clip=ancestor.getBoundingClientRect();
              if(style.overflowX!=='visible' && (x<clip.left || x>=clip.right))
                return false;
              if(style.overflowY!=='visible' && (y<clip.top || y>=clip.bottom))
                return false;
            }
            const hit = document.elementFromPoint(
              rect.left + rect.width / 2, rect.top + rect.height / 2
            );
            return hit !== button && !button.contains(hit);
          }).map(button => {
            const rect = button.getBoundingClientRect();
            const hit = document.elementFromPoint(
              rect.left + rect.width / 2, rect.top + rect.height / 2
            );
            return {label: button.getAttribute('aria-label') || button.textContent,
              hit: hit?.className, top: rect.top, bottom: rect.bottom};
          }),
          panel: (() => {
            const panel = document.querySelector('#transfer-dialog');
            if (!panel) return {left: 0, right: 0, bottom: 0};
            const rect = panel.getBoundingClientRect();
            return {left: rect.left, right: rect.right, bottom: rect.bottom};
          })()
        })"""
    )
    assert metrics["scrollWidth"] <= metrics["width"]
    assert metrics["unnamedButtons"] == 0
    assert metrics["coveredTransferControls"] == []
    assert metrics["panel"]["left"] >= 0
    assert metrics["panel"]["right"] <= metrics["width"]
    assert metrics["panel"]["bottom"] <= page.viewport_size["height"]


def file_details_dialog(page: Any, filename: str):
    dialog = page.locator("dialog.file-preview.file-details")
    expect(dialog).to_be_visible()
    expect(dialog).to_have_attribute("aria-labelledby", "preview-title")
    assert dialog.evaluate("element=>element.matches(':modal')")
    expect(dialog.get_by_role("heading", name=filename, exact=True)).to_be_visible()
    expect(dialog.locator("#file-details-reason")).to_contain_text("Download")
    download = dialog.get_by_role("link", name="Download Original", exact=True)
    expect(download).to_be_visible()
    expect(download).to_have_count(1)
    expect(download).to_have_attribute("download", filename)
    expect(
        dialog.get_by_role("button", name="Back to files", exact=True)
    ).to_have_count(0)
    expect(
        dialog.get_by_role("button", name="Close Preview", exact=True)
    ).to_be_visible()
    metadata = dialog.locator("dl").evaluate("""element => Object.fromEntries(
      [...element.querySelectorAll('dt')].map(term=>[
        term.textContent.trim(),term.nextElementSibling?.textContent.trim()
      ]))""")
    assert set(metadata) == {"Type", "Size", "Added"}
    assert all(value and value != "—" for value in metadata.values())
    bounds = dialog.bounding_box()
    viewport = page.viewport_size
    assert bounds is not None
    assert bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= viewport["width"]
    assert bounds["y"] >= 0 and bounds["y"] + bounds["height"] <= viewport["height"]
    assert bounds["width"] <= 520
    assert bounds["height"] < viewport["height"] - 20
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    assert dialog.locator("video,audio,canvas,iframe").count() == 0
    return dialog, metadata


def assert_rendered_pdf_page(page: Any, filename: str, number: int):
    canvas = page.get_by_role("img", name=f"{filename}, page {number}", exact=True)
    expect(canvas).to_be_visible(timeout=20000)
    expect(canvas).to_be_in_viewport()
    assert canvas.evaluate("""canvas => {
      const context=canvas.getContext('2d');
      const data=context.getImageData(0,0,canvas.width,canvas.height).data;
      let dark=0;
      for(let i=0;i<data.length;i+=4)
        if(data[i+3]>0 && data[i]<150 && data[i+1]<150 && data[i+2]<150) dark++;
      return dark>100;
    }"""), "PDF page must contain rendered glyphs, not an empty canvas"
    return canvas


def assert_pdf_header_layout(page: Any, dialog: Any) -> None:
    expect(dialog.locator(".preview-header")).to_have_count(1)
    toolbar = dialog.locator(".pdf-toolbar")
    # Search with the outline, and zoom. Both belong to the one header.
    expect(toolbar).to_have_count(2)
    expect(dialog.locator(".preview-header .pdf-toolbar")).to_have_count(2)
    layout = dialog.evaluate("""element => {
      const header=element.querySelector('.preview-header').getBoundingClientRect();
      const scroll=element.querySelector('.pdf-scroll').getBoundingClientRect();
      return {headerHeight:header.height,headerBottom:header.bottom,
        scrollTop:scroll.top};
    }""")
    # Phone readers use a second row for navigation and accessible touch targets.
    max_height = 120 if page.viewport_size["width"] <= 720 else 72
    assert layout["headerHeight"] <= max_height, "Preview controls must stay compact"
    assert abs(layout["scrollTop"] - layout["headerBottom"]) <= 1, (
        "PDF viewport must start below the one header, without another bar"
    )
    if page.viewport_size["width"] > 720:
        header = dialog.locator(".preview-header").bounding_box()
        for name in ("Find in PDF", "Zoom in", "Zoom Out", "PDF View Options"):
            control = toolbar.get_by_role("button", name=name, exact=True)
            expect(control).to_be_visible()
            bounds = control.bounding_box()
            assert bounds["y"] >= header["y"] - 1
            assert bounds["y"] + bounds["height"] <= header["y"] + header["height"] + 1


def wait_for_opening_picture(page: Any) -> None:
    """Wait until the player has finished its own seek to a preview picture.

    On a slow CPU that seek can end after the test starts playback or adds its
    own seek, and then it moves the position or ends the test's wait.
    """
    page.wait_for_function(
        """() => {
            const element = document.querySelector("movi-player");
            return element?.duration > 4 && element.paused && !element.seeking &&
                element.player.getState() === "paused";
        }"""
    )


def assert_pdf_canvas_budget(dialog: Any, *, max_canvases: int | None = 5) -> None:
    sizes = dialog.locator(".pdf-page canvas").evaluate_all(
        "canvases=>canvases.map(canvas=>canvas.width*canvas.height)"
    )
    assert sizes
    if max_canvases is not None:
        assert len(sizes) <= max_canvases
    assert all(size <= 2_000_000 for size in sizes)
    assert sum(sizes) <= 10_000_000


def assert_single_appearance(page: Any) -> None:
    assert page.locator("html").get_attribute("data-theme") in {"light", "dark"}
    # The login form and the drive each load after the session check.
    appearance = page.get_by_role("button", name="Change Appearance", exact=True)
    expect(appearance.or_(page.locator('input[type="password"]')).first).to_be_visible()
    if not page.locator('input[type="password"]').first.is_visible():
        expect(appearance).to_be_visible()


def set_appearance(page: Any, theme: str) -> None:
    page.evaluate(
        """theme => {
          localStorage.setItem('tgdrive.appearance', theme);
          window.dispatchEvent(new CustomEvent(
            'tgdrive:appearance-changed', {detail: theme}
          ));
        }""",
        theme,
    )
    root = page.locator("html")
    expect(root).to_have_attribute("data-theme", theme)
    expect(root).to_have_css("color-scheme", theme)
    expect(root).to_have_attribute("data-mantine-color-scheme", theme)


def _contrast(foreground: str, background: str) -> float:
    def luminance(value: str) -> float:
        assert value.startswith("rgb("), value
        channels = [float(channel) / 255 for channel in re.findall(r"[\d.]+", value)]
        assert len(channels) == 3, value
        assert all(0 <= channel <= 1 for channel in channels), value
        linear = [
            channel / 12.92
            if channel <= 0.04045
            else ((channel + 0.055) / 1.055) ** 2.4
            for channel in channels
        ]
        return sum(
            channel * weight
            for channel, weight in zip(linear, (0.2126, 0.7152, 0.0722), strict=True)
        )

    darker, lighter = sorted([luminance(foreground), luminance(background)])
    return (lighter + 0.05) / (darker + 0.05)


def assert_readable(text: Any) -> None:
    """Compare text with the color behind it, as the browser resolved both."""
    foreground, background = text.evaluate("""node => {
      let behind=node;
      while(behind.parentElement &&
        getComputedStyle(behind).backgroundColor==='rgba(0, 0, 0, 0)')
        behind=behind.parentElement;
      return [getComputedStyle(node).color,
        getComputedStyle(behind).backgroundColor];
    }""")
    assert _contrast(foreground, background) >= 4.5, (foreground, background)


def assert_theme_contrast(page: Any) -> None:
    values = page.evaluate("""() => {
      const probe=document.createElement('span');
      document.body.append(probe);
      try {
        return Object.fromEntries(['--surface','--ink','--muted','--action',
          '--on-action','--action-soft','--on-action-soft','--danger','--on-danger']
          .map(key=>{
            probe.style.color=`var(${key})`;
            return [key,getComputedStyle(probe).color];
          }));
      } finally {
        probe.remove();
      }
    }""")

    for foreground, background in [
        ("--ink", "--surface"),
        ("--muted", "--surface"),
        ("--on-action", "--action"),
        ("--on-action-soft", "--action-soft"),
        ("--on-danger", "--danger"),
    ]:
        assert _contrast(values[foreground], values[background]) >= 4.5, (
            foreground,
            background,
            values,
        )

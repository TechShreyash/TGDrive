"""Settings dialog, controls and progress for preview regeneration."""

from __future__ import annotations

import pytest

from tests.support.browser_fixtures import expect, login

pytestmark = pytest.mark.e2e
pytest_plugins = ("tests.support.browser_fixtures",)

ENDPOINT = "**/api/v1/settings/thumbnails/rebuild"


def test_owner_chooses_a_mode_then_pauses_resumes_and_sees_issues(server, desktop):
    _, page = desktop
    state = {
        "status": "idle",
        "phase": "Ready",
        "total": 0,
        "processed": 0,
        "generated": 0,
        "skipped": 0,
        "failed": 0,
        "source_bytes": 0,
        "failed_files": [],
    }
    requests = []

    def answer(route):
        if route.request.method == "POST":
            action = route.request.url.rsplit("/", 1)[1]
            requests.append((action, route.request.post_data_json))
            if action == "rebuild":
                state.update(
                    status="running",
                    phase="Regenerating",
                    total=4,
                    processed=2,
                    thumbnails_generated=1,
                    failed=1,
                    failed_files=[{"name": "bad.png", "reason": "Unreadable"}],
                )
            elif action == "pause":
                state.update(status="paused", phase="Paused")
            elif action == "resume":
                state.update(status="running", phase="Regenerating")
        route.fulfill(json=state)

    page.route(ENDPOINT, answer)
    page.route(ENDPOINT + "/*", answer)
    login(page, server.url)
    page.goto(f"{server.url}/?view=settings&section=cache")
    regenerate = page.get_by_role(
        "button", name="Regenerate Thumbnails, Posters, and Storyboards"
    )
    desktop_size = page.viewport_size
    page.set_viewport_size({"width": 320, "height": 640})
    label = regenerate.locator(".mantine-Button-label")
    expect(label).to_be_visible()
    # A phone shows the whole label.
    assert label.evaluate("label => label.scrollWidth <= label.clientWidth + 1")
    page.set_viewport_size(desktop_size)
    regenerate.click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_label("Missing or failed only")).to_be_checked()
    dialog.get_by_role("button", name="Cancel", exact=True).click()
    expect(dialog).to_have_count(0)
    assert requests == []

    page.get_by_role(
        "button", name="Regenerate Thumbnails, Posters, and Storyboards"
    ).click()
    dialog.get_by_label("Everything (force)").check()
    dialog.get_by_role("button", name="Start Regeneration").click()
    expect(dialog).to_have_count(0)
    expect(page.get_by_text("2 / 4 files checked · 50%")).to_be_visible()
    page.get_by_text("Failed or skipped files (1)").click()
    expect(page.get_by_text("bad.png: Unreadable")).to_be_visible()

    page.get_by_role("button", name="Pause", exact=True).click()
    page.get_by_role("button", name="Resume", exact=True).click()
    expect(page.get_by_role("button", name="Pause", exact=True)).to_be_visible()
    assert requests == [
        ("rebuild", {"confirmed": True, "mode": "force"}),
        ("pause", {}),
        ("resume", {}),
    ]

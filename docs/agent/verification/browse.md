# Browse and return to a file

An owner can browse a folder and return to the same page and focused item.
Starred and Trash use paged listings with their own refresh behavior.

## Sub-features

- `folder-back` restores the listing page and focus after opening a folder.
- `marked-next` visits Starred and Trash beyond page one and recovers from a failed or stale Next request.

## How to get to it (user POV)

- Open **My Files**, use **Next Page**, open a folder and use browser Back.
- In the sidebar, open **Starred** or **Trash**, then choose **Next Page**.

## Driving it with Playwright

Use an owner session and a fixture with entries spanning two pages. Choose the
later-page folder by its accessible button name, press Enter, and wait for its
heading. Use browser Back and confirm the same page and focus on its folder
button. Repeat for available mobile and desktop variants. In Starred and
Trash, check the later page and the behavior of Next and Retry from the mapped
scenario.

~~~bash
TGDRIVE_E2E=1 uv run --frozen --group e2e python -m pytest -q \
  tests/browser/test_browser_workspace.py::test_back_returns_focus_to_opened_folder_on_its_page \
  tests/browser/test_browser_marked.py::test_previous_cancels_next_and_stale_cursor_refreshes_page_one
~~~

## Gotchas

- A small hosted catalog cannot prove later-page behavior. Use the approved fixture with enough entries or report the hosted sub-feature pending.
- An automatic update does not select a new page. For the stale-cursor behavior use the fixture's controlled Next response. See the [paging decision](../../adr/0001-page-starred-and-trash-in-server-order.md).

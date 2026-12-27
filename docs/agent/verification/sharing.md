# Share and revoke access

An owner can create a link to a disposable file or folder, check the visitor's
view, and revoke that link from Shared Links.

## Sub-features

- `share-create` creates a scoped link from the file or folder actions.
- `share-open` opens the visitor view without owner cookies.
- `share-revoke` removes access through the specific link.
- `download-link` creates, extends or adds a link that downloads one file.
- `visitor-search` finds items anywhere inside the shared folder.

## How to get to it (user POV)

- Open a file or folder's **Actions for …**, choose **Share Link**, then **Create Share Link**.
- Open the copied link in a separate signed-out browser.
- Open **Shared Links** from the owner sidebar, find the test link, and choose **Revoke Link**.
- Open a file's **Actions for …** and choose **Copy Download Link**. It is listed under **Shared Links → Download Links**.
- In the visitor view of a folder, use **Search Shared Folder**.

## Driving it with Playwright

Start with an approved disposable file or folder. Give the link a unique
label, open the copied URL in `browser.new_context()`, and verify the intended
file or folder and the absence of owner upload controls. When testing download,
use **Download Original** and verify the bytes. Revoke the specific link from
the owner session and reload the visitor view. Check for the unavailable
outcome or access denial for that same URL.

~~~bash
TGDRIVE_E2E=1 uv run --frozen --group e2e python -m pytest -q \
  tests/browser/test_browser_public_sharing.py::test_public_share_stays_readonly_across_move_and_revocation \
  tests/browser/test_browser_share_links.py::test_independent_share_ui_and_public_download_revocation \
  tests/browser/test_browser_share_links.py::test_download_link_dialog_shows_extends_and_adds_links \
  tests/browser/test_browser_scoped_search.py::test_visitor_searches_the_whole_shared_folder
~~~

## Gotchas

- A second tab with owner cookies does not prove signed-out access.
- A copied link grants access. Keep its URL and any password out of shared evidence and revoke the test link after the run.

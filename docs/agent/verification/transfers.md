# Upload and download a file

An owner can upload a sample, track it through publishing, and retrieve the
original bytes from the drive.

## Sub-features

- `upload-folder` uploads from the destination in My Files.
- `upload-transfers` starts from Transfers and follows the redirect to My Files.
- `download-original` retrieves the exact original after completion.

## How to get to it (user POV)

- In **My Files**, open the test folder, then choose **New** and **Upload Files**.
- In **Transfers**, choose **New**. Confirm it opens **My Files** with the upload actions, then choose **Upload Files**.
- In My Files, open the uploaded item and choose **Download Original** in its preview.

## Driving it with Playwright

Use a disposable Telegram-backed folder for hosted proof. Open the native
chooser by clicking **Upload Files** inside `page.expect_file_chooser()` and
assign a small generated sample with `set_files()`. In **Transfers**, wait for **Completed**. Confirm the row in the intended folder. Use `page.expect_download()`
on **Download Original**, then compare SHA-256 with the original.
For a range or multipart change also check `Content-Range` and the exact bytes,
using the authenticated request from the browser in the same approved context.

~~~bash
TGDRIVE_E2E=1 uv run --frozen --group e2e python -m pytest -q \
  tests/browser/test_browser_upload_pipeline.py::test_device_receipts_finish_while_telegram_waits_and_survive_tab_close \
  tests/browser/test_browser_transfer_panel.py::test_transfer_history_filters_cleared_records_and_empty_state \
  tests/browser/test_browser_previews.py::test_safe_document_previews_download_and_pdf_canvas
~~~

## Gotchas

- Browser acceptance precedes publishing. A transfer reaching the server or appearing in Transfers is only intermediate evidence.
- The fixture reproduces UI transitions. Use the hosted run for proof of a real Telegram round trip.

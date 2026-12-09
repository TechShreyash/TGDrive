# Play an original video

An owner can open and seek through an original video, return to its saved
position, and inspect a playback report when diagnosing a wait.

## Sub-features

- `original-play` starts the original video and confirms real progress.
- `original-seek-resume` seeks, closes and reopens the preview, then resumes.
- `original-report` opens playback diagnostics from the player.

## How to get to it (user POV)

- Open a supported video in My Files and use the preview's player controls.
- Reopen the same video to see its saved position.
- Open **Playback Diagnostics** from the player's controls or wait feedback.

## Driving it with Playwright

Use a supported video in the approved fixture. Open the video by name, play,
then seek using the player's controls. Confirm playback advances after the seek
before closing. Reopen the same file as the same owner, confirm its saved
position and use the player to continue. For buffering diagnostics, follow the
controlled delay in the existing fixture and check the report describes it.

~~~bash
TGDRIVE_E2E=1 uv run --frozen --group e2e python -m pytest -q \
  tests/browser/test_browser_player_resume.py::test_normal_play_resumes_and_completion_clears_position \
  tests/browser/test_browser_player_controls.py::test_playback_diagnostics_copy_or_select_without_file_identity
~~~

## Gotchas

- Buffered bytes alone do not prove that pictures or audio advance.
- Playback proof is scoped to the tested codec, browser, visibility state, and source. Use a hosted run for Telegram delivery evidence.

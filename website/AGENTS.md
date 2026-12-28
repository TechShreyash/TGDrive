# TGDrive frontend guide (`website/`)

Ground UI changes in [PRODUCT.md](../PRODUCT.md) and the
[frontend contracts](../docs/development.md#frontend-contracts).

- **Find a page:** `src/app/AppShell.tsx` names the sidebar entries, `src/app/App.tsx`
  loads their pages from `src/features/`. **Backups** is
  `features/settings/StorageView.tsx` with `features/backup/ChannelBackup.tsx`.
- **Change a text:** search `docs/` and `tests/` for the old words too. Guides quote
  labels, and Chromium tests find controls by them.
- **Demo visitors** see settings but cannot change them: disable the control, do not hide
  it. The [server must refuse](../docs/agent/README.md#add-an-api-route) as well.
- Use existing `@mantine/core` controls first. Only reach for
  [ui-sdk](../.agents/skills/ui-sdk/SKILL.md) when Mantine lacks the interaction
  (read `website/node_modules/@ui-sdk/react/docs/llms.txt` as the index).
- `movi-player` and `pdfjs-dist` are [patched packages](vendor/README.md); never edit
  `node_modules`.

## Checks (from the repository root)

- Lint and types: `npm run check --prefix website`
- One test: `npm test --prefix website -- src/<path>`. Running Vitest from the root skips
  its configuration and also runs copies in other worktrees.
- Format: `npm run format --prefix website`
- Everything, with the production build: `bash scripts/check.sh frontend`
- See it with sample data, without Telegram:
  [preview](../docs/development.md#preview-with-sample-content).
- Check rendered changes in light and dark at `1536×695` and `390×844`, and
  [prove them in Chromium](../tests/AGENTS.md#browser-tests).

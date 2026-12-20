# TGDrive frontend guide (`website/`)

Ground UI changes in [PRODUCT.md](../PRODUCT.md) and
[frontend contracts](../docs/development.md#frontend-contracts)
(`src/app/style.css`, `src/shared/design-system.css`, `src/shared/DesignSystem.tsx`,
`src/shared/theme.ts`).

- Use existing `@mantine/core` controls first. Only reach for
  [ui-sdk](../.agents/skills/ui-sdk/SKILL.md) when Mantine lacks the interaction
  (read `website/node_modules/@ui-sdk/react/docs/llms.txt` as the index).
- Fast inner loop from repo root:
  - `npm run check --prefix website` (`oxlint` + `tsc --noEmit`)
  - `npx --prefix website vitest run <test-file>`
  - `npm run format --prefix website`
- Full frontend verification: `bash scripts/check.sh frontend` (includes
  `test:viewers`, Vitest, and `vite build`).
- Rebuild `npm run build --prefix website` before running Chromium E2E tests in
  `tests/browser/` (enforced by `tests/support/browser_fixtures.py`).
- Verify rendered UI changes in light and dark themes at desktop (`1536×695`)
  and phone (`390×844`) viewports.

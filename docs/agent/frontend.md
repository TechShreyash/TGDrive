# Frontend conventions for agents

1. Ground every UI change in [PRODUCT.md](../../PRODUCT.md) and
   [frontend contracts](../development.md#frontend-contracts)
   (`website/src/app/style.css`, `website/src/shared/design-system.css`,
   `website/src/shared/DesignSystem.tsx`, `website/src/shared/theme.ts`).
2. Use existing `@mantine/core` controls first. When Mantine lacks the required
   interaction, follow [ui-sdk](../../.agents/skills/ui-sdk/SKILL.md): read
   `website/node_modules/@ui-sdk/react/docs/llms.txt` as the index, and search
   `core.md` by heading (plus `rendering.md` when authoring a new primitive).
3. Verify rendered behavior in light and dark themes at desktop (`1536×695`)
   and phone (`390×844`) viewports with the session's built-in browser controls
   (or `agent-browser` when unavailable), then run the frontend formatting,
   typecheck, unit, build, and Playwright checks from
   [agent testing guide](testing.md) and
   [validation commands](../development.md#validation-commands).

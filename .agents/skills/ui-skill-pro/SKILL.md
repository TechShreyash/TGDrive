---
name: ui-skill-pro
description: Frontend UI design, implementation, and visual verification for TGDrive (React, Mantine, ui-sdk).
---

# UI Skill Pro

TGDrive uses React, Vite, `@mantine/core`, and `@ui-sdk/react` for custom primitives. Read [PRODUCT.md](../../../PRODUCT.md), [website/AGENTS.md](../../../website/AGENTS.md), and [frontend contracts](../../../docs/development.md#frontend-contracts) first. Resolve conflicts in favor of TGDrive's incumbent Mantine components, tokens, and layout density.

## Steps

1. **Reuse existing primitives first.** Start with `@mantine/core` controls and TGDrive's shared styling (`website/src/app/style.css`, `website/src/shared/design-system.css`, `website/src/shared/DesignSystem.tsx`, `website/src/shared/theme.ts`). Only reach for [ui-sdk](../ui-sdk/SKILL.md) when Mantine lacks the interaction or keyboard/ARIA behavior.
2. **Design for real TGDrive states.** Handle empty, loading, error, long-filename, and active-transfer states cleanly. Keep labels short and direct; pair color cues with a label, icon, or shape; keep touch targets usable on phone layouts.
3. **Keep motion purposeful and fast.** Animate composite-only properties (`transform`, `opacity`), respect `prefers-reduced-motion`, and skip decorative motion on high-frequency file actions.
4. **Verify rendered behavior and checks.** Check light and dark themes at desktop (`1536×695`) and phone (`390×844`) viewports, then run `scripts/check.sh frontend` (and rebuild `website/dist` before running matching Playwright scenarios in `tests/browser/`).

**Done when:** the UI matches `PRODUCT.md` and frontend contracts across light/dark and desktop/phone viewports, and frontend + affected browser checks pass (or are reported pending).

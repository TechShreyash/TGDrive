---
name: ui-skill-pro
description: Frontend UI design, implementation, review, and polish for TGDrive. Routes the task to matching component, layout, accessibility, motion, and review skills.
---

# UI Skill Pro

TGDrive uses React, Vite, `@mantine/core`, and `@ui-sdk/react` for custom primitives. Read [PRODUCT.md](../../../PRODUCT.md) and [frontend conventions](../../../docs/agent/frontend.md) first, and resolve guidance conflicts in favor of TGDrive's incumbent Mantine components, tokens, and [frontend contracts](../../../docs/development.md#frontend-contracts).

## Steps

1. **Load project UI context.** Run Impeccable's `context` command for the target under `website/` per [impeccable](../impeccable/SKILL.md) (or read `PRODUCT.md`, target components, and CSS directly if the launcher is unavailable), and load the matching Impeccable command playbook.
2. **Select 1–3 narrow skills.** Pick only the smallest matching set for the task rather than loading broad overlaps:
   - **Branch or PR diff review:** [interface-review](../interface-review/SKILL.md)
   - **Whole screen or flow audit:** [better-interface](../better-interface/SKILL.md)
   - **New UI direction or alternatives:** [frontend-design](../frontend-design/SKILL.md), [build-design](../build-design/SKILL.md), [variant](../variant/SKILL.md), or [emil-prototype](../emil-prototype/SKILL.md)
   - **Existing screen polish:** [ui-taste](../ui-taste/SKILL.md) or [emil-design-eng](../emil-design-eng/SKILL.md)
   - **Custom interaction outside Mantine:** [ui-sdk](../ui-sdk/SKILL.md)
   - **Scoped concern:** pick from the routing table below.

| Task | Guides |
| --- | --- |
| Structure, responsive layout, accessibility | [better-layout](../better-layout/SKILL.md), [better-accessibility](../better-accessibility/SKILL.md), [viewport-audit](../viewport-audit/SKILL.md), [fix-layout-shift](../fix-layout-shift/SKILL.md) |
| Visual polish, tokens, interface copy | [better-ui](../better-ui/SKILL.md), [better-colors](../better-colors/SKILL.md), [better-typography](../better-typography/SKILL.md), [better-writing](../better-writing/SKILL.md), [emil-design-eng](../emil-design-eng/SKILL.md) |
| Motion and interaction | [better-motion](../better-motion/SKILL.md), [state-machine](../state-machine/SKILL.md), [animate](../animate/SKILL.md), [review-animations](../review-animations/SKILL.md), [animation-performance](../animation-performance/SKILL.md), [gestures](../gestures/SKILL.md) |

3. **Implement and verify.** Follow the selected skill(s) within TGDrive's existing visual system and verify rendered desktop/mobile, light/dark, and Playwright/frontend checks per [frontend conventions](../../../docs/agent/frontend.md) and [agent testing guide](../../../docs/agent/testing.md).

**Done when:** the selected 1–3 skills and TGDrive's frontend contracts are applied, and the required browser, theme, viewport, build, and test checks are executed or reported pending.

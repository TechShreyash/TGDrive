---
name: ui-skill-pro
description: Route TGDrive frontend design, implementation, review, and polish through Impeccable, Jakub Krehel's interface skills, and Emil Kowalski's design engineering skills. Automatically select the subskills that match the surface and task.
---

# UI Skill Pro

Read `docs/agent/frontend.md` from the repository root for TGDrive's component
and verification conventions. Load applicable guidance from each group. Use
TGDrive's product brief, existing Mantine components, and UI conventions to
resolve differences in guidance.

- **Impeccable.** Load your agent's Impeccable skill or the
  [shared Impeccable skill](../impeccable/SKILL.md). Load project context for the
  target under `website/` and choose the matching command reference, such as
  design, critique, polish, adapt, or animate.
- **Jakub Krehel.** For changes to a branch or PR, use
  [interface-review](../interface-review/SKILL.md). For a whole screen or flow,
  use [better-interface](../better-interface/SKILL.md). For scoped edits, use
  the guides for the affected concerns below.
- **Emil Kowalski.** Use [emil-design-eng](../emil-design-eng/SKILL.md) for
  general interaction and component guidance. Use a narrower skill when the
  request matches one below.

| Task | Jakub Krehel | Emil Kowalski |
| --- | --- | --- |
| Structure, responsive behavior, accessibility | [Layout](../better-layout/SKILL.md), [accessibility](../better-accessibility/SKILL.md), [viewport audit](../viewport-audit/SKILL.md) | [Design engineering](../emil-design-eng/SKILL.md), [layout shift](../fix-layout-shift/SKILL.md) |
| Visual polish and interface copy | [UI](../better-ui/SKILL.md), [colors](../better-colors/SKILL.md), [typography](../better-typography/SKILL.md), [writing](../better-writing/SKILL.md) | [Design engineering](../emil-design-eng/SKILL.md) |
| Motion and interaction | [Motion](../better-motion/SKILL.md), [interaction states](../state-machine/SKILL.md) | [Animate](../animate/SKILL.md), [review animations](../review-animations/SKILL.md), [animation performance](../animation-performance/SKILL.md), [gestures](../gestures/SKILL.md) |
| New UI and alternatives | [Build design](../build-design/SKILL.md), [variant](../variant/SKILL.md) | [Prototype](../emil-prototype/SKILL.md), [design engineering](../emil-design-eng/SKILL.md) |

Select the specific entries whose descriptions match the request. The full
collections are listed by source in the repository's `skills-lock.json`.

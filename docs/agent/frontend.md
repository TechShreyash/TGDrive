# Frontend workflow for agents

1. Read the product brief and use UI Skill Pro to select design and interaction
   guidance for the task. The existing UI Skills CLI entry point is
   `npx ui-skills start`.
   [Product brief](../../PRODUCT.md) · [UI Skill Pro](../../.agents/skills/ui-skill-pro/SKILL.md) · [UI Skills router](../../.agents/skills/ui-skills-root/SKILL.md)
2. Use the frontend-design skill for new screens or substantial visual changes.
   Use ui-taste to review and polish existing screens. Ground typography, color,
   spacing, and motion in TGDrive's existing design and the workflow at hand.
   [Frontend design](../../.agents/skills/frontend-design/SKILL.md) · [UI taste](../../.agents/skills/ui-taste/SKILL.md)
3. Prefer existing Mantine controls. For custom interactions, follow the
   ui-sdk skill and read `website/node_modules/@ui-sdk/react/docs/llms.txt`.
   When building a new primitive, read `core.md` and `rendering.md` in the same
   directory. [UI SDK skill](../../.agents/skills/ui-sdk/SKILL.md)
4. Use the session's built-in browser controls for ad hoc checks when
   available. Choose the relevant Playwright checks for the behavior you
   changed. [Agent testing guide](testing.md)

---
name: code-review-pro
description: Run TGDrive's post-implementation review with Matt Pocock's Standards and Spec review, Cursor's deep maintainability audit, and a deslop pass. Use for a Code Review Pro request or when asked to review completed TGDrive changes.
---

# Code Review Pro

Read all three skill files before reviewing the change.

- [Code Review](../code-review/SKILL.md) owns the Standards and Spec review.
- [Thermo-Nuclear Code Quality Review](../thermo-nuclear-code-quality-review/SKILL.md) adds a structural pass for complexity, ownership boundaries, and maintainability.
- [Deslop](../deslop/SKILL.md) adds a pass for style drift and unnecessary code introduced by the change.

Use one comparison for all three passes. Use the requested ref or the pull request
base. For a local topic branch, use `dev` when available. For uncommitted work on
`dev`, use `HEAD`. State the chosen ref and include relevant untracked files.
Use the current task as the spec when its requirements are available in the chat.

Follow Code Review's Standards and Spec workflow. Add structural and deslop
findings to Standards with file and line references. Keep findings from the
same hunk together when they describe the same problem.

When the user explicitly runs Code Review Pro after implementation, apply
scoped, behavior-preserving Deslop edits and run the relevant checks. For a
findings-only review or when this skill is selected automatically, report
cleanup opportunities as findings. Describe structural changes as proposals
unless the user asks to implement them.

---
name: architecture-review-pro
description: Review TGDrive's module design and maintainability. Combine Improve Codebase Architecture with Thermo-Nuclear Code Quality Review and Deslop. Use for an Architecture Review Pro request or an architecture review of a module, subsystem, or change.
---

# Architecture Review Pro

Read all three skills before reviewing.

- [Improve Codebase Architecture](../improve-codebase-architecture/SKILL.md) owns scoping, domain vocabulary, the HTML report, and the follow-up discussion.
- [Thermo-Nuclear Code Quality Review](../thermo-nuclear-code-quality-review/SKILL.md) looks for structural regressions and simplifications that remove complexity.
- [Deslop](../deslop/SKILL.md) looks for unnecessary code and style drift introduced by the change.

Use the scope from Improve Codebase Architecture for all three passes. When the
review is about a diff, use the same comparison for the maintainability and
deslop passes. For a subsystem review, use recent changes in that subsystem
to identify which friction is new.

Use the architecture report to present the candidates in recommendation order.
Include maintainability and deslop evidence with the relevant candidate.
Report isolated cleanup findings briefly, with file and line references.
Use the follow-up discussion to explore the candidate the user picks.
Apply code changes only when implementation or cleanup is requested.

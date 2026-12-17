---
name: code-review-pro
description: Code review of completed TGDrive changes across Standards, Spec, maintainability, and slop. Use when reviewing a branch, PR, or uncommitted work.
---

# Code Review Pro

Read all three skills before starting the review:

- [Code Review](../code-review/SKILL.md) owns the two-axis Standards and Spec review.
- [Thermo-Nuclear Code Quality Review](../thermo-nuclear-code-quality-review/SKILL.md) checks structural complexity, ownership boundaries, and maintainability.
- [Deslop](../deslop/SKILL.md) catches style drift and unnecessary code introduced by the change.

## Steps

1. **Pin one comparison.** Use the requested ref or pull request base across all three passes; default to `dev` for a local topic branch or `HEAD` for uncommitted work on `dev`. State the ref and include relevant untracked files.
2. **Gather Standards and Spec inputs.** Pass TGDrive's documented standards to the Standards axis (`AGENTS.md`, `CONTRIBUTING.md`, `docs/development.md#code-conventions`, `docs/development.md#frontend-contracts`, `docs/architecture.md`, `GLOSSARY.md`, and relevant `docs/adr/` entries). Use the linked issue/spec or current task requirements from chat for the Spec axis.
3. **Aggregate without merging axes.** Run Code Review's workflow alongside Thermo-Nuclear and Deslop against the pinned comparison. Fold structural and deslop findings into `## Standards` with `file:line` references (grouping findings from the same hunk), and keep `## Spec` separate.
4. **Act by invocation mode.** When the user explicitly invokes Code Review Pro post-implementation (or asks for fixes), apply scoped, behavior-preserving Deslop edits and run the affected checks; otherwise report cleanup opportunities and structural changes as proposals.

**Done when:** all three passes cover the pinned ref, `## Standards` and `## Spec` appear separately with `file:line` citations, and any applied Deslop edits are verified with checks.

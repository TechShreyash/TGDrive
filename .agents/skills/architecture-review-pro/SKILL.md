---
name: architecture-review-pro
description: Architecture review of TGDrive module design, deepening opportunities, and maintainability.
disable-model-invocation: true
---

# Architecture Review Pro

Read all three skills before starting the review:

- [Improve Codebase Architecture](../improve-codebase-architecture/SKILL.md) owns scoping, `GLOSSARY.md` and `docs/adr/` alignment, the HTML report, and follow-up grilling.
- [Thermo-Nuclear Code Quality Review](../thermo-nuclear-code-quality-review/SKILL.md) checks for structural regressions and simplifications that delete complexity.
- [Deslop](../deslop/SKILL.md) catches style drift and unnecessary code introduced by recent changes.

## Steps

1. **Scope and compare.** Use the scope from Improve Codebase Architecture across all three passes. When reviewing a diff, pin one comparison ref (`dev`, PR base, or `HEAD` for uncommitted work on `dev`) for both Thermo-Nuclear and Deslop rather than `Deslop`'s default `main`. For a subsystem review, inspect recent subsystem commits to separate new friction from legacy structure.
2. **Analyze in parallel terms.** Ground domain nouns in [GLOSSARY.md](../../../GLOSSARY.md), respect [docs/adr/](../../../docs/adr/), and use [codebase-design](../codebase-design/SKILL.md) terms (`module`, `interface`, `depth`, `seam`, `adapter`, `leverage`, `locality`). Gather maintainability and deslop evidence alongside each deepening candidate.
3. **Present the report.** Render candidates in recommendation order via the HTML report, attach maintainability and deslop evidence to the matching candidate, and list isolated cleanup findings briefly with `file:line` references. Keep the review read-only until the user picks a candidate to explore or requests cleanup.

**Done when:** the HTML report covers the agreed scope with every deepening candidate grounded in `GLOSSARY.md` and `codebase-design`, maintainability and deslop findings attached with `file:line` citations, and the user prompted to choose a candidate.

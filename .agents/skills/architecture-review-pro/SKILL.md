---
name: architecture-review-pro
description: Architecture review of TGDrive module depth, seams, and maintainability across a module, subsystem, or diff.
disable-model-invocation: true
---

# Architecture Review Pro

Surface architectural friction and propose **deepening opportunities** that turn shallow modules or monoliths into deep, testable, AI-navigable modules. Read [codebase-design.md](codebase-design.md) for the exact vocabulary (**module**, **interface**, **depth**, **seam**, **adapter**, **leverage**, **locality**) and [HTML-REPORT.md](HTML-REPORT.md) when rendering a visual report.

## Steps

1. **Scope before scanning (YAGNI).** Take the user's named module, subsystem, or diff; otherwise inspect `git log --oneline -n 40` to focus on high-churn hotspots first. When reviewing a diff, pin one comparison ref (`dev`, PR base, or `HEAD` for uncommitted work on `dev`). Read [GLOSSARY.md](../../../GLOSSARY.md) and relevant [docs/adr/](../../../docs/adr/) entries first.
2. **Explore for friction.** For a broad subsystem scan, spawn a fresh read-only subagent to walk the scope and gather evidence on:
   - Understanding one concept requiring bouncing across many shallow modules.
   - Giant monoliths (>1,000 lines) mixing unrelated responsibilities or forcing multi-chunk reads.
   - Pure helpers extracted solely for testability while real bugs hide in orchestration (lost **locality**).
   - Tightly coupled modules leaking across seams, feature logic in shared paths, or duplicate helpers.
   - Structural regressions and AI slop in recent commits (`file:line` citations).
   - Apply the **deletion test**: would deleting a layer concentrate complexity or just move it?
3. **Present ranked candidates.** Use `GLOSSARY.md` nouns for the domain and `codebase-design.md` terms for architecture. Note ADR conflicts only when real friction justifies reopening an ADR.
   - Render candidates in recommendation order (`Strong`, `Worth exploring`, `Speculative`) in a self-contained HTML report written to `$TMPDIR/architecture-review-<timestamp>.html` (falling back to `/tmp`), attaching maintainability/slop findings with `file:line` citations and a **Top recommendation**.
   - Keep the review read-only until the user picks a candidate.
4. **Grill the chosen candidate.** Once the user picks a candidate, read [../grilling/SKILL.md](../grilling/SKILL.md) and [../domain-modeling/SKILL.md](../domain-modeling/SKILL.md) to walk through seam placement, interface shape, surviving tests, `GLOSSARY.md` updates, and ADRs for load-bearing rejections.

**Done when:** the HTML report covers the agreed scope with every candidate grounded in `GLOSSARY.md` and `codebase-design.md`, maintainability/slop evidence cited with `file:line`, and the user prompted to choose a candidate.

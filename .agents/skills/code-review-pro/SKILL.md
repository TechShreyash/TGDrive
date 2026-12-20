---
name: code-review-pro
description: Self-contained TGDrive review across Standards, Spec, maintainability, and AI slop.
disable-model-invocation: true
---

# Code Review Pro

Two-axis review of completed TGDrive changes. Keep `## Standards` and `## Spec` separate so passing one axis never masks a failure on the other.

## Steps

1. **Pin one comparison.** Use the requested ref or PR base; default to `dev` for a topic branch or `HEAD` for uncommitted work on `dev`. Inspect `git diff --merge-base <ref>` (or `git diff HEAD`), untracked files (`git ls-files --others --exclude-standard`), and `git log <ref>..HEAD --oneline`. Confirm the ref resolves and the diff is non-empty first.
2. **Gather inputs.**
   - **Standards:** `AGENTS.md`, `CONTRIBUTING.md`, `docs/development.md#code-conventions`, `docs/development.md#frontend-contracts`, `docs/architecture.md`, `GLOSSARY.md`, and relevant `docs/adr/` entries. Skip anything tooling (`ruff`, `pyright`, `oxlint`, `tsc`, `prettier`) already enforces.
   - **Spec:** the linked GitHub issue/spec (`docs/agent/issue-tracker.md`) or task requirements in chat. If none exists, note `"no spec available"` under `## Spec`.
3. **Run both axes.** For diffs under 300 lines or touching at most 3 files, run both axes directly in-context; for larger diffs or merged batches, dispatch parallel read-only subagents for Standards and Spec.
   - **`## Standards` (hard violations, structural maintainability, slop, smells):**
     - **Documented standards breaches** (hard violation, cite file + rule).
     - **Structural maintainability** (presumptive blockers unless justified): pushing a file past ~1,000 lines when it can be decomposed; ad-hoc special-case branching tangled into busy flows; feature logic leaking into shared paths; thin pass-through wrappers or speculative abstractions; unnecessary `Any`/casts obscuring a seam; duplicating an existing canonical helper; non-atomic updates or avoidable sequential orchestration; missed "code judo" simplification that deletes whole branches.
     - **AI slop:** redundant narration comments, abnormal defensive `try/except` on trusted paths, deeply nested blocks needing guard clauses, style drift.
     - **Judgement-call smells** (Fowler baseline — always labelled as judgement calls; repo standards override): mysterious names, duplicated code, feature envy, data clumps, primitive obsession, repeated switches, shotgun surgery, divergent change, message chains.
   - **`## Spec`:**
     - Missing or partial requirements (quote spec line).
     - Unrequested scope creep.
     - Implemented behavior that looks wrong against acceptance criteria.
4. **Act by invocation mode.** Report findings with `file:line` citations grouped by hunk and end with a one-line per-axis summary (without merging or reranking across axes). When invoked post-implementation (or asked to fix), fix hard violations, bugs, and scoped behavior-preserving slop items, then run the affected targeted checks; leave judgement calls as one-line notes.

**Done when:** the pinned ref is covered, `## Standards` and `## Spec` are reported separately with `file:line` citations, and any applied fixes are verified with checks.

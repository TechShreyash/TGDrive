# GitHub issue tracker

Issues and specs live in GitHub Issues for `TechShreyash/TGDrive`. Use `gh`
from the checkout for all tracker operations. Before every write, confirm
`gh api user --jq .login` returns `TechShreyash` and
`gh repo view --json nameWithOwner --jq .nameWithOwner` returns
`TechShreyash/TGDrive`. Follow [SECURITY.md](../../SECURITY.md) for security
reports.

- Create a spec or ticket with `gh issue create --title "<title>" --body-file <file>`.
- View a ticket with `gh issue view <number> --json number,title,body,labels,comments`.
- Find tickets with `gh issue list`, using `--state` and `--label` filters.
- Comment with `gh issue comment` and edit labels with `gh issue edit`. Post the
  resolution comment before closing with `gh issue close`.

## Sub-issues and dependencies

- Add a sub-issue with `gh issue create --parent <parent>` or
  `gh issue edit <parent> --add-sub-issue <child>`.
- Record a dependency with `gh issue edit <child> --add-blocked-by <blocker>`.
  A ticket is unblocked when all its blockers are closed.

On versions without those flags, including `gh` 2.46, use `gh api`. Get an
issue's numeric database ID with
`gh api repos/TechShreyash/TGDrive/issues/<number> --jq .id`.

- Add a sub-issue:
  `gh api --method POST repos/TechShreyash/TGDrive/issues/<parent>/sub_issues -F sub_issue_id=<child-id>`.
- Record a dependency:
  `gh api --method POST repos/TechShreyash/TGDrive/issues/<child>/dependencies/blocked_by -F issue_id=<blocker-id>`.
- List open blockers:
  `gh api --paginate repos/TechShreyash/TGDrive/issues/<child>/dependencies/blocked_by --jq '.[] | select(.state == "open") | .number'`,
  or count open blockers:
  `gh api repos/TechShreyash/TGDrive/issues/<child> --jq .issue_dependencies_summary.blocked_by`.

If native relationships are unavailable, put `Part of #<parent>` and
`Blocked by: #<blocker>` at the top of the child body.

## Pull requests as a triage surface

**PRs as a request surface: no.**

## Wayfinding

Keep the map in an issue labelled `wayfinder:map`. Use sub-issues for tickets
and label them `wayfinder:research`, `wayfinder:prototype`, `wayfinder:grilling`,
or `wayfinder:task` (or list children in the map body when sub-issues are
unavailable).

Find the first open, unassigned child with no open blockers:

~~~bash
gh api --paginate repos/TechShreyash/TGDrive/issues/<map>/sub_issues \
  --jq '.[] | select(.state == "open" and (.assignees | length) == 0 and .issue_dependencies_summary.blocked_by == 0) | "#\(.number) \(.title)"'
~~~

Claim it with `gh issue edit <number> --add-assignee @me`. Resolve it by posting
the answer as a comment, closing the issue, and adding a context pointer (gist +
link) under the map's `## Decisions so far` heading.

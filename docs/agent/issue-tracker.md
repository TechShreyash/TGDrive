# GitHub issue tracker

Issues and specs live in GitHub Issues for `TechShreyash/TGDrive`. Use `gh`
from the checkout for tracker operations. Before every write, confirm `gh auth status`
succeeds and `gh repo view --json nameWithOwner --jq .nameWithOwner` points to
the intended repository (`TechShreyash/TGDrive` or your fork). Follow
[SECURITY.md](../../SECURITY.md) for security reports.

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

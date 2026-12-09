# GitHub issue tracker

Issues and specs live in GitHub Issues for `TechShreyash/TGDrive`. Use the GitHub
CLI from the checkout for all tracker operations. Before every write, confirm
`gh api user --jq .login` returns `TechShreyash` and
`gh repo view --json nameWithOwner --jq .nameWithOwner` returns
`TechShreyash/TGDrive`. Follow [SECURITY.md](../../SECURITY.md) for security
reports.

- Publish a spec or ticket with `gh issue create --title "<title>" --body-file <file>`.
- Fetch a ticket with `gh issue view <number> --json number,title,body,labels,comments`.
- Find tickets with `gh issue list`, using state and label filters as needed.
- Comment with `gh issue comment` and edit labels with `gh issue edit`.
  Post the resolution before closing with `gh issue close`.

## Sub-issues and dependencies

- Add a sub-issue with `gh issue create --parent <parent>` or
  `gh issue edit <parent> --add-sub-issue <child>`.
- Record a dependency with `gh issue edit <child> --add-blocked-by <blocker>`.
  A ticket is unblocked when all its blockers are closed.

On versions without these flags, including `gh` 2.46, use `gh api`. Get an
issue's numeric database ID with
`gh api repos/TechShreyash/TGDrive/issues/<number> --jq .id`.

- Add a sub-issue with
  `gh api --method POST repos/TechShreyash/TGDrive/issues/<parent>/sub_issues -F sub_issue_id=<child-id>`.
- Record a dependency with
  `gh api --method POST repos/TechShreyash/TGDrive/issues/<child>/dependencies/blocked_by -F issue_id=<blocker-id>`.
- List open blockers with
  `gh api --paginate repos/TechShreyash/TGDrive/issues/<child>/dependencies/blocked_by --jq '.[] | select(.state == "open") | .number'`.

If native relationships are unavailable, use `Part of #<parent>` and
`Blocked by: #<blocker>` in the child body.

## Pull requests as a triage surface

**PRs as a request surface: no.**

## Wayfinding

Keep the map in an issue labelled `wayfinder:map`. Use sub-issues for tickets
and label them `wayfinder:research`, `wayfinder:prototype`, `wayfinder:grilling`,
or `wayfinder:task`. If sub-issues are unavailable, list the children in the map.

Start with the first open, unassigned child with no open blockers. Claim it with
`gh issue edit <number> --add-assignee @me`. To resolve it, comment with the
answer, close the issue, and add a short decision and link to the map.

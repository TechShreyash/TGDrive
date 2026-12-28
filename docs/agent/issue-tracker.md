# GitHub issue tracker

Issues and specs live in GitHub Issues of `TechShreyash/TGDrive`. Pull requests are not
requests to triage. Security reports follow [SECURITY.md](../../SECURITY.md) and never
become an issue.

Before every write, check that `gh auth status` succeeds and that
`gh repo view --json nameWithOwner --jq .nameWithOwner` names the intended repository
(`TechShreyash/TGDrive` or your fork).

- Read a ticket: `gh issue view <number> --json number,title,body,labels,comments`
- Find tickets: `gh issue list --state all --label <label> --search "<words>"`
- Create one: `gh issue create --title "<title>" --body-file <file>`. Forms are only for
  the website, so add `bug` or `enhancement` with `--label`.
- [Label](triage-labels.md) it: `gh issue edit <number> --add-label <label>`
- Close it: post the result with `gh issue comment`, then run `gh issue close`.

## Sub-issues and dependencies

These calls work with every version of `gh`. They need the database ID of an issue, not
its number: `gh api repos/TechShreyash/TGDrive/issues/<number> --jq .id`.

- Add a sub-issue:
  `gh api --method POST repos/TechShreyash/TGDrive/issues/<parent>/sub_issues -F sub_issue_id=<child-id>`
- Record that a ticket waits for another:
  `gh api --method POST repos/TechShreyash/TGDrive/issues/<child>/dependencies/blocked_by -F issue_id=<blocker-id>`
- List its open blockers. Without any, the ticket is ready to start:
  `gh api --paginate repos/TechShreyash/TGDrive/issues/<child>/dependencies/blocked_by --jq '.[] | select(.state == "open") | .number'`

If GitHub refuses these calls, put `Part of #<parent>` and `Blocked by: #<blocker>` at
the top of the child's body.

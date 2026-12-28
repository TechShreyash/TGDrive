---
name: tgdrive-release
description: Prepare a TGDrive release or version bump, release PR, tag, or GitHub release.
disable-model-invocation: true
---

# TGDrive release

Read [docs/release.md](../../../docs/release.md) first; it is the canonical procedure. This skill is the short checklist of release steps and invariants.

## Approval gates

Get explicit owner approval before pushing the release branch, pushing the
`vX.Y.Z` tag, or publishing the GitHub release (see
[owner approval rules](../../../AGENTS.md#owner-approval-rules)).

## Steps

1. **Choose the version.** Inspect changes since the last application tag (`git describe --tags --abbrev=0 --match 'v[0-9]*.[0-9]*.[0-9]*'`; viewer-package tags are separate): patch for fixes, docs, or maintenance; minor for features including breaking changes (with upgrade steps documented); major only when the owner directs. Any explicit owner-chosen version wins.
2. **Sync every version copy.** Set the version in `pyproject.toml` (the authority), then update every copy:
   - `tgdrive/__init__.py`
   - `website/package.json`
   - both root version entries in `website/package-lock.json`
   - the `tgdrive` project entry in `uv.lock`
   - the Docker image version label in `Dockerfile`
3. **Verify sync locally:** run `python3 scripts/check_release_version.py`.
4. **Update user docs** whose settings, defaults, or limits changed, and the lines listed in [Switch the guides on release day](../../../docs/release.md#switch-the-guides-on-release-day).
5. **Open the release PR (`dev` → `main`).** Name the target version, summary of changes, compatibility notes, and the exact validation actually run. Run the CI workflow with suite `all` on the candidate and the [fresh-install smoke checks](../../../docs/release.md#fresh-install-smoke-checks) first.
6. **Tag the merged `main` commit** (only after `dev` → `main` merges):

~~~bash
git switch main
git pull --ff-only origin main
python3 scripts/check_release_version.py --tag vX.Y.Z
git tag -a vX.Y.Z -m "Release TGDrive X.Y.Z"
~~~

7. **Publish.** When authorized, push the tag and wait for its CI run and for **Publish image**. Then draft/publish the GitHub release per [docs/release.md](../../../docs/release.md), linking the PR, exact commit, and comparison with the previous application tag.

## Invariants

- **Immutable tags:** fix mistakes with a new patch/minor version; published tags stay unchanged.
- **Tag target:** tag only the fast-forwarded `main` merge commit (never `dev` or an unmerged commit).
- **Release history:** record changes in commit messages and the GitHub release rather than creating or editing `CHANGELOG.md`.
- **Honest reporting:** report only checks, deployments, and live Telegram runs actually executed on the candidate commit.

**Done when:** `scripts/check_release_version.py` passes cleanly for all synced files (and `--tag vX.Y.Z` on `main` when tagging) and every requested PR, tag, or release step is complete or awaiting explicit owner push/publish approval.

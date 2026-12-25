---
name: keepachangelog-manager-cli
description: Write user-facing mastodon_mock changelog entries with kaclm and follow the repository release workflow.
---

# Changelog and releases

The canonical file is CHANGELOG.md at the repository root. Add an entry under
Unreleased with `uv run kaclm add --change-type fixed --message "…"`, choosing
the change type that fits. Run `uv run make UV=uv changelog-sync` to validate and
format the changelog and copy it to docs/CHANGELOG.md. Review both diffs.

## Writing entries

Write for someone using the mock server or its client tooling. Describe the
observable change in plain English. For a fix, name the action and the symptom
the user experienced. For example, “Polling notification settings could cause
concurrent posts to fail.”

Omit chat summaries, Jira ticket close-out text, test results, and implementation
notes. Skip entries for internal work such as build script changes, code
reformatting, and README edits. Leave out defensive reassurance about unrelated
damage, data loss, or operations on the user's machine.

Use ordinary sentences with minimal Markdown. Reserve code formatting for a
literal command, option, or identifier when the exact spelling matters.

## Release workflow migration

Repositories are migrating from tag-first to prepare-first releases. Inspect
each repository's workflows before advising on a release. The installed kaclm
version alone cannot tell you which process a repository uses.

- **Prepare-first (this repository)**. Run Prepare Release, review and merge
  the tested version bump PR without `[skip ci]`, then review and publish the
  draft created on main by `github-release --pending-only`. The publish workflow
  runs `release-verify --tag` and uploads packages built from the tagged commit.
- **Legacy tag-first**. If the draft comes from Unreleased and the release
  workflow runs `release-bump`, publishing precedes the bump PR. Follow that
  repository's instructions until it migrates.

During migration, check for drafts created from Unreleased. Never publish one
as a prepared release. Get approval before deleting a stale draft. Preserve
historical tags. Editing a changelog alone authorizes no commit, push or release.

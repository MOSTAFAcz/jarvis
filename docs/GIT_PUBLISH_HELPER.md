# Git Publish Helper

`scripts/git-publish.sh` is a narrowly scoped helper for publishing the current branch of a worktree to its configured upstream.

## Usage

Run it from the root of the worktree that should be published:

```bash
./scripts/git-publish.sh "commit message"
```

All AI agents (opencode, Codex, Copilot, Claude, and any other assistant working in this repository) must follow the same rules:

1. Do not invoke the script unless the user explicitly approves publishing in the current session.
2. Do not invoke it from automation, CI, hooks, or a background task.
3. Before invoking it, refresh and verify the current `origin/main`, confirm the worktree branch and upstream are both non-`main`, and confirm no other agent's worktree or migration files are being modified.
4. Use the script as the only commit/push path for an approved handoff; do not run raw `git commit`, `git push`, `git merge`, `git rebase`, or force-push afterward.
5. If any safety check fails, stop, report the exact failure, and wait for user instruction. Do not bypass checks or edit the script to make the failure disappear.
6. A successful script run only commits and pushes the current branch. It does not merge, release, tag, deploy, use SSH/Pi, or touch any remote host beyond the configured Git upstream.

## What it does

- Verifies the repository state, Git locks, conflicts, and in-progress operations.
- Refuses detached `HEAD`, `main` as the source branch, and upstreams targeting `main`.
- Requires an explicitly configured upstream and revalidates it immediately before commit and push.
- Shows the worktree status and exits cleanly when there are no local changes.
- Scans changed and staged files for sensitive names/paths, symlinks, gitlinks, and obvious secret content.
- Runs `git diff --check` on both working tree and staged content.
- Stages all worktree changes, commits them, and pushes only the current branch to its configured upstream.
- Never switches branches, merges, rebases, force pushes, deploys, or contacts SSH/Pi hosts.

## Safety notes

- A successful push does not mean a merge, release, or deployment happened.
- The script refuses to publish symlinks because their targets cannot be safely content-scanned.
- Large files and binary files can trigger a safety refusal when they cannot be reliably scanned.
- Run only from an isolated worktree with a non-`main` branch and a non-`main` upstream target.
- Do not use this helper to publish migration conflicts or partial WP-14/WP-15 integration work. Resolve those in their own worktrees first.

## Exit behavior

- `0`: no changes, or commit/push completed successfully.
- Nonzero: any safety check, Git state check, commit, or push failed.

## Regression tests

```bash
tests/git_publish_helper/run_tests.sh
```

The harness uses temporary directories and local bare Git repositories only. It never contacts the real GitHub remote and never modifies another worktree.

#!/usr/bin/env bash
set -uo pipefail

SCRIPT="${SCRIPT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/scripts/git-publish.sh}"
ROOT="${ROOT:-$(mktemp -d /tmp/jgp-tests.XXXXXX)}"
PASS=0
FAIL=0
LAST_LOG=""
WORK=""

setup() {
  local name="$1" branch d
  branch="$name"
  d="$ROOT/$name"
  mkdir -p "$d"
  git init -q "$d/work"
  git -C "$d/work" checkout -q -b "$branch"
  git -C "$d/work" config user.email "test@example.invalid"
  git -C "$d/work" config user.name "Test"
  git -C "$d/work" config commit.gpgsign false
  git -C "$d/work" config core.autocrlf false
  git init -q --bare "$d/remote.git"
  printf 'base\n' > "$d/work/README.md"
  git -C "$d/work" add README.md
  git -C "$d/work" commit -q -m base
  git -C "$d/work" remote add origin "$d/remote.git"
  git -C "$d/work" push -q -u origin "$branch"
  git --git-dir="$d/remote.git" symbolic-ref HEAD "refs/heads/$branch"
  WORK="$d/work"
}

report_pass() {
  PASS=$((PASS + 1))
  printf 'PASS %s\n' "$1"
}

report_fail() {
  FAIL=$((FAIL + 1))
  printf 'FAIL %s\n' "$1" >&2
  if [ -n "$LAST_LOG" ] && [ -f "$LAST_LOG" ]; then
    python3 - "$LAST_LOG" >&2 <<'PY'
import sys
with open(sys.argv[1], "r", errors="replace") as f:
    for line in f.readlines()[-40:]:
        sys.stderr.write(line)
PY
  fi
}

run_publish() {
  local name="$1" expected="$2" cwd="${3:-$WORK}" log rc
  log="$ROOT/$name.log"
  LAST_LOG="$log"
  if (cd "$cwd" && "$SCRIPT" "automated test commit" >"$log" 2>&1); then
    rc=0
  else
    rc=$?
  fi
  if [ "$expected" = "ok" ]; then
    [ "$rc" -eq 0 ]
  else
    [ "$rc" -ne 0 ]
  fi
}

remote_file_contains() {
  local d="$1" branch="$2" path="$3" needle="$4" content
  content="$(git --git-dir="$d/remote.git" show "$branch:$path" 2>/dev/null || true)"
  CONTENT="$content" NEEDLE="$needle" python3 -c 'import os,sys; sys.exit(0 if os.environ["NEEDLE"] in os.environ["CONTENT"] else 1)'
}

remote_file_exists() {
  local d="$1" branch="$2" path="$3"
  git --git-dir="$d/remote.git" cat-file -e "$branch:$path" 2>/dev/null
}

remote_file_absent() {
  local d="$1" branch="$2" path="$3"
  ! remote_file_exists "$d" "$branch" "$path"
}

remote_count() {
  git --git-dir="$1/remote.git" rev-list --count "$2"
}

test_normal() {
  local d="$ROOT/normal"
  setup normal
  printf 'hello\n' > "$WORK/note.txt"
  if run_publish normal ok && remote_file_contains "$d" normal note.txt hello; then
    report_pass normal
  else
    report_fail normal
  fi
}

test_multiple() {
  local d="$ROOT/multiple"
  setup multiple
  printf 'one\n' > "$WORK/one.txt"
  printf 'two\n' > "$WORK/two.txt"
  printf 'changed\n' >> "$WORK/README.md"
  if run_publish multiple ok && remote_file_contains "$d" multiple one.txt one && remote_file_contains "$d" multiple two.txt two && remote_file_contains "$d" multiple README.md changed; then
    report_pass multiple
  else
    report_fail multiple
  fi
}

test_no_changes() {
  local d="$ROOT/no_changes"
  setup no_changes
  if run_publish no_changes ok && [ "$(remote_count "$d" no_changes)" -eq 1 ]; then
    report_pass no_changes
  else
    report_fail no_changes
  fi
}

test_ahead_no_changes() {
  local d="$ROOT/ahead"
  setup ahead
  printf 'local\n' > "$WORK/local.txt"
  git -C "$WORK" add local.txt
  git -C "$WORK" commit -q -m local
  if run_publish ahead ok && remote_file_contains "$d" ahead local.txt local; then
    report_pass ahead
  else
    report_fail ahead
  fi
}

test_detached() {
  setup detached
  git -C "$WORK" checkout -q --detach
  printf 'x\n' > "$WORK/x.txt"
  if run_publish detached fail; then
    report_pass detached
  else
    report_fail detached
  fi
}

test_main_source() {
  setup main_source
  git -C "$WORK" branch -m main
  git -C "$WORK" push -q -u origin main
  printf 'x\n' > "$WORK/x.txt"
  if run_publish main_source fail; then
    report_pass main_source
  else
    report_fail main_source
  fi
}

test_missing_upstream() {
  setup missing_upstream
  git -C "$WORK" branch --unset-upstream
  printf 'x\n' > "$WORK/x.txt"
  if run_publish missing_upstream fail; then
    report_pass missing_upstream
  else
    report_fail missing_upstream
  fi
}

test_sensitive_env() {
  local d="$ROOT/sensitive_env"
  setup sensitive_env
  printf 'TOKEN=abc\n' > "$WORK/.env"
  if run_publish sensitive_env fail && remote_file_absent "$d" sensitive_env .env; then
    report_pass sensitive_env
  else
    report_fail sensitive_env
  fi
}

test_diff_check() {
  local d="$ROOT/diff_check"
  setup diff_check
  printf 'trailing   \n' > "$WORK/bad.txt"
  if run_publish diff_check fail && remote_file_absent "$d" diff_check bad.txt; then
    report_pass diff_check
  else
    report_fail diff_check
  fi
}

test_missing_tracking_ref() {
  local d="$ROOT/missing_ref"
  setup missing_ref
  git -C "$WORK" update-ref -d "refs/remotes/origin/missing_ref"
  printf 'ok\n' > "$WORK/ok.txt"
  if run_publish missing_ref ok && remote_file_contains "$d" missing_ref ok.txt ok; then
    report_pass missing_ref
  else
    report_fail missing_ref
  fi
}

test_staged_unstaged() {
  local d="$ROOT/staged_unstaged"
  setup staged_unstaged
  printf 'staged\n' > "$WORK/staged.txt"
  git -C "$WORK" add staged.txt
  printf 'unstaged\n' > "$WORK/unstaged.txt"
  if run_publish staged_unstaged ok && remote_file_contains "$d" staged_unstaged staged.txt staged && remote_file_contains "$d" staged_unstaged unstaged.txt unstaged; then
    report_pass staged_unstaged
  else
    report_fail staged_unstaged
  fi
}

test_secret_content() {
  local d="$ROOT/secret_content"
  setup secret_content
  printf 'password = "real_secret_value_123"\n' > "$WORK/config.txt"
  if run_publish secret_content fail && remote_file_absent "$d" secret_content config.txt; then
    report_pass secret_content
  else
    report_fail secret_content
  fi
}

test_merge_state() {
  local d="$ROOT/merge_state"
  setup merge_state
  printf '%s\n' "$(git -C "$WORK" rev-parse HEAD)" > "$WORK/.git/MERGE_HEAD"
  printf 'x\n' > "$WORK/x.txt"
  if run_publish merge_state fail && remote_file_absent "$d" merge_state x.txt; then
    report_pass merge_state
  else
    report_fail merge_state
  fi
}

test_upstream_main() {
  setup upstream_main
  git -C "$WORK" push -q origin HEAD:main
  git -C "$WORK" branch --set-upstream-to=origin/main upstream_main >/dev/null
  printf 'x\n' > "$WORK/x.txt"
  if run_publish upstream_main fail; then
    report_pass upstream_main
  else
    report_fail upstream_main
  fi
}

test_subdir() {
  local d="$ROOT/subdir"
  setup subdir
  mkdir -p "$WORK/a/b"
  printf 'deep\n' > "$WORK/a/b/deep.txt"
  if run_publish subdir ok "$WORK/a/b" && remote_file_contains "$d" subdir a/b/deep.txt deep; then
    report_pass subdir
  else
    report_fail subdir
  fi
}

test_symlink_worktree() {
  local d="$ROOT/symlink_worktree"
  setup symlink_worktree
  mkdir -p "$d/outside"
  printf 'TOPSECRET=real_secret_value_123456789\n' > "$d/outside/secret.txt"
  ln -s "$d/outside/secret.txt" "$WORK/leak.txt"
  printf 'safe\n' > "$WORK/safe.txt"
  if run_publish symlink_worktree fail && remote_file_absent "$d" symlink_worktree leak.txt && remote_file_absent "$d" symlink_worktree safe.txt; then
    report_pass symlink_worktree
  else
    report_fail symlink_worktree
  fi
}

test_staged_symlink() {
  local d="$ROOT/staged_symlink"
  setup staged_symlink
  mkdir -p "$d/outside"
  printf 'TOPSECRET=real_secret_value_123456789\n' > "$d/outside/secret.txt"
  ln -s "$d/outside/secret.txt" "$WORK/leak.txt"
  git -C "$WORK" add leak.txt
  rm "$WORK/leak.txt"
  printf 'safe\n' > "$WORK/leak.txt"
  git -C "$WORK" update-index --skip-worktree leak.txt
  if run_publish staged_symlink fail && remote_file_absent "$d" staged_symlink leak.txt; then
    report_pass staged_symlink
  else
    report_fail staged_symlink
  fi
}

test_binary_secret() {
  local d="$ROOT/binary_secret"
  setup binary_secret
  python3 - "$WORK/blob.bin" <<'PY'
import sys
with open(sys.argv[1], "wb") as f:
    f.write(b"\x00\x01\x02-----BEGIN OPENSSH PRIVATE KEY-----\x00real_secret_value_123456789\x00")
PY
  if run_publish binary_secret fail && remote_file_absent "$d" binary_secret blob.bin; then
    report_pass binary_secret
  else
    report_fail binary_secret
  fi
}

test_oversized_secret() {
  local d="$ROOT/oversized"
  setup oversized
  python3 - "$WORK/huge.txt" <<'PY'
import sys
with open(sys.argv[1], "wb") as f:
    f.write(b"padding\n" * (2 * 1024 * 1024 // 8 + 2))
    f.write(b"AKIA1234567890ABCDEF\n")
PY
  if run_publish oversized fail && remote_file_absent "$d" oversized huge.txt; then
    report_pass oversized
  else
    report_fail oversized
  fi
}

test_weird_filename() {
  local d="$ROOT/weird_filename"
  setup weird_filename
  printf 'password = "real_secret_value_123"\n' > "$WORK/odd name.txt"
  printf 'password = "real_secret_value_456"\n' > "$WORK/odd
name.txt"
  if run_publish weird_filename fail && remote_file_absent "$d" weird_filename "odd name.txt"; then
    report_pass weird_filename
  else
    report_fail weird_filename
  fi
}

test_non_fast_forward() {
  local d="$ROOT/non_fast_forward"
  setup non_fast_forward
  git clone -q "$d/remote.git" "$d/other"
  git -C "$d/other" config user.email "test@example.invalid"
  git -C "$d/other" config user.name "Test"
  printf 'remote\n' > "$d/other/remote.txt"
  git -C "$d/other" add remote.txt
  git -C "$d/other" commit -q -m remote
  git -C "$d/other" push -q origin HEAD:non_fast_forward
  printf 'local\n' > "$WORK/local.txt"
  if run_publish non_fast_forward fail && remote_file_absent "$d" non_fast_forward local.txt && remote_file_contains "$d" non_fast_forward remote.txt remote; then
    report_pass non_fast_forward
  else
    report_fail non_fast_forward
  fi
}

main() {
  mkdir -p "$ROOT"
  test_normal
  test_multiple
  test_no_changes
  test_ahead_no_changes
  test_detached
  test_main_source
  test_missing_upstream
  test_sensitive_env
  test_diff_check
  test_missing_tracking_ref
  test_staged_unstaged
  test_secret_content
  test_merge_state
  test_upstream_main
  test_subdir
  test_symlink_worktree
  test_staged_symlink
  test_binary_secret
  test_oversized_secret
  test_weird_filename
  test_non_fast_forward
  printf 'TOTAL=%d PASS=%d FAIL=%d\n' "$((PASS + FAIL))" "$PASS" "$FAIL"
  [ "$FAIL" -eq 0 ]
}

main "$@"

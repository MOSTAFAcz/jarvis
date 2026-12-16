#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat >&2 <<'EOF'
Usage: ./scripts/git-publish.sh "commit message"

Safely stages, commits, and pushes the current worktree branch to its configured upstream.
EOF
}

die() {
  echo "git-publish: ERROR: $*" >&2
  exit 1
}

warn() {
  echo "git-publish: $*" >&2
}

info() {
  echo "git-publish: $*"
}

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || die "required command not found: $1"
}

BRANCH=""
UPSTREAM=""
CANDIDATES=()
declare -A CANDIDATE_SEEN=()

check_git_state() {
  git rev-parse --is-inside-work-tree >/dev/null 2>&1 || die "not inside a Git repository"

  local git_dir common_dir toplevel lock
  git_dir="$(git rev-parse --absolute-git-dir)"
  toplevel="$(git rev-parse --show-toplevel)"
  [ -n "$git_dir" ] && [ -n "$toplevel" ] || die "unable to determine git directories"
  common_dir="$(git -C "$toplevel" rev-parse --git-common-dir)"
  case "$common_dir" in
    /*) ;;
    *) common_dir="$toplevel/$common_dir" ;;
  esac

  if [ -d "$git_dir/rebase-apply" ] || [ -d "$git_dir/rebase-merge" ]; then
    die "rebase in progress; resolve Git state manually before publishing"
  fi
  if [ -f "$git_dir/MERGE_HEAD" ] || [ -f "$common_dir/MERGE_HEAD" ]; then
    die "merge in progress; resolve Git state manually before publishing"
  fi
  if [ -f "$git_dir/CHERRY_PICK_HEAD" ] || [ -f "$common_dir/CHERRY_PICK_HEAD" ]; then
    die "cherry-pick in progress; resolve Git state manually before publishing"
  fi
  if [ -f "$git_dir/REVERT_HEAD" ] || [ -f "$common_dir/REVERT_HEAD" ]; then
    die "revert in progress; resolve Git state manually before publishing"
  fi
  if [ -f "$git_dir/BISECT_LOG" ] || [ -f "$common_dir/BISECT_LOG" ]; then
    die "bisect in progress; resolve Git state manually before publishing"
  fi

  for lock in index.lock HEAD.lock; do
    if [ -f "$git_dir/$lock" ] || [ -f "$common_dir/$lock" ]; then
      die "Git lock file present ($lock); Git state may be ambiguous"
    fi
  done

  if [ -n "$(git -C "$toplevel" ls-files -u)" ]; then
    die "unmerged conflicts detected; resolve conflicts before publishing"
  fi
}

resolve_branch() {
  local branch
  branch="$(git symbolic-ref --quiet --short HEAD 2>/dev/null || true)"
  [ -n "$branch" ] || die "detached HEAD is not supported; checkout a branch first"
  printf '%s\n' "$branch"
}

resolve_upstream() {
  local branch="$1" upstream remote remote_branch
  upstream="$(git for-each-ref --format='%(upstream:short)' "refs/heads/$branch")"
  [ -n "$upstream" ] || die "current branch '$branch' has no configured upstream; set upstream explicitly before publishing"

  remote="${upstream%%/*}"
  remote_branch="${upstream#*/}"
  [ -n "$remote" ] && [ -n "$remote_branch" ] && [ "$remote_branch" != "$upstream" ] || \
    die "configured upstream '$upstream' is not a remote tracking branch"

  git remote get-url "$remote" >/dev/null 2>&1 || die "configured remote '$remote' does not exist"

  if ! git show-ref --verify --quiet "refs/remotes/$remote/$remote_branch"; then
    warn "local remote-tracking ref refs/remotes/$remote/$remote_branch is missing; push will target configured upstream if remote accepts it"
  fi

  printf '%s\t%s\t%s\n' "$upstream" "$remote" "$remote_branch"
}

revalidate_upstream() {
  local expected_remote="$1" expected_branch="$2" info remote remote_branch
  info="$(resolve_upstream "$BRANCH")"
  UPSTREAM="$(printf '%s' "$info" | cut -f1)"
  remote="$(printf '%s' "$info" | cut -f2)"
  remote_branch="$(printf '%s' "$info" | cut -f3)"
  [ "$remote" = "$expected_remote" ] || die "upstream remote changed during publish ($expected_remote -> $remote); aborting"
  [ "$remote_branch" = "$expected_branch" ] || die "upstream branch changed during publish ($expected_branch -> $remote_branch); aborting"
  [ "$remote_branch" != "main" ] || die "configured upstream target '$UPSTREAM' points to 'main'; refusing to publish"
}

show_status() {
  local status
  status="$(git status --short)"
  if [ -z "$status" ]; then
    info "no local changes to publish"
    return 1
  fi

  info "current branch: $BRANCH"
  info "configured upstream: $UPSTREAM"
  info "changed files:"
  git status --short
  return 0
}

add_candidate() {
  local path="$1"
  [ -n "$path" ] || return 0
  if [ -z "${CANDIDATE_SEEN["$path"]+x}" ]; then
    CANDIDATE_SEEN["$path"]=1
    CANDIDATES+=("$path")
  fi
}

collect_candidate_files() {
  CANDIDATES=()
  CANDIDATE_SEEN=()
  local field status path expect_old=0
  while IFS= read -r -d '' field; do
    [ -n "$field" ] || continue
    if [ "$expect_old" -eq 1 ]; then
      add_candidate "$field"
      expect_old=0
      continue
    fi
    status="${field:0:2}"
    path="${field:3}"
    add_candidate "$path"
    if [[ "$status" == R* || "$status" == C* ]]; then
      expect_old=1
    fi
  done < <(git status --porcelain -z --untracked-files=all)
}

is_safe_env_example() {
  local base="$1"
  case "$base" in
    .env.example|.env.sample|.env.template|.env.dist) return 0 ;;
    *) return 1 ;;
  esac
}

check_path_safety() {
  local path="$1"
  if [ -z "$path" ]; then
    die "encountered empty path in candidate list"
  fi
  case "$path" in
    /*) die "absolute path is not allowed: $path" ;;
    ../*|*/../*|*/..|..) die "path escapes worktree: $path" ;;
  esac
}

check_sensitive_filenames() {
  local path base lower
  local -a bad=()
  for path in "${CANDIDATES[@]}"; do
    check_path_safety "$path"
    base="$(basename "$path")"
    lower="$(printf '%s' "$base" | tr '[:upper:]' '[:lower:]')"

    if [ -L "$path" ]; then
      bad+=("$path (symlink; cannot safely verify target content)")
      continue
    fi

    if [[ "$lower" == ".env" || "$lower" == .env.* ]]; then
      if ! is_safe_env_example "$lower"; then
        bad+=("$path (sensitive env file)")
        continue
      fi
    fi

    case "$lower" in
      *.pem|*.key|*.p12|*.pfx|*.p8|*.jks|*.keystore|*.der|*.crt|*.cer|*.p7b|*.asc)
        bad+=("$path (private key/certificate material)")
        continue
        ;;
      id_rsa|id_rsa.*|id_dsa|id_dsa.*|id_ecdsa|id_ecdsa.*|id_ed25519|id_ed25519.*|*.ppk)
        bad+=("$path (private key file)")
        continue
        ;;
      *.db|*.db-shm|*.db-wal|*.db-journal|*.sqlite|*.sqlite3|*.sqlite2|*.sqlitedb)
        bad+=("$path (database file)")
        continue
        ;;
      *.dump|*.bak|*.backup|*.old|*.orig)
        bad+=("$path (backup/dump artifact)")
        continue
        ;;
      *secret*.json|*secrets*.json|*secret*.yml|*secrets*.yml|*secret*.yaml|*secrets*.yaml|*credential*.json|*credentials*.json|*credential*.yml|*credentials*.yml|*credential*.yaml|*credentials*.yaml)
        bad+=("$path (secret/credential file)")
        continue
        ;;
      *.kdbx|*.token|*.tokens)
        bad+=("$path (secret/token store)")
        continue
        ;;
    esac

    case "$path" in
      */.ssh/*|.ssh/*|*/secrets/*|secrets/*|*/private/*|private/*)
        bad+=("$path (sensitive path)")
        continue
        ;;
    esac
  done

  if [ "${#bad[@]}" -gt 0 ]; then
    warn "sensitive files detected; refusing to publish:"
    printf '  - %s\n' "${bad[@]}" >&2
    die "remove or unstage sensitive files before publishing"
  fi
}

scan_content_for_secrets() {
  local path
  local -a existing=()
  for path in "${CANDIDATES[@]}"; do
    if [ -L "$path" ]; then
      existing+=("$path")
      continue
    fi
    if [ -e "$path" ] && [ ! -d "$path" ]; then
      existing+=("$path")
    fi
  done
  [ "${#existing[@]}" -gt 0 ] || return 0

  local scan_output=""
  if ! scan_output="$(python3 - "${existing[@]}" <<'PY'
import os
import re
import sys

paths = sys.argv[1:]

high_confidence = [
    ("private key material", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )?PRIVATE KEY-----")),
    ("GitHub token", re.compile(r"\b(?:ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|gho_[A-Za-z0-9]{20,}|ghu_[A-Za-z0-9]{20,}|ghs_[A-Za-z0-9]{20,}|ghr_[A-Za-z0-9]{20,})\b")),
    ("AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("Slack token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("Discord bot token-like value", re.compile(r"\b[MNO][A-Za-z\d_-]{23,}\.[A-Za-z\d_-]{6}\.[A-Za-z\d_-]{27,}\b")),
    ("generic API secret", re.compile(r"(?i)\b(?:api[_-]?key|secret[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|password|passwd)\b\s*[:=]\s*['\"](?!<|REDACTED|CHANGEME|changeme|example|dummy|test|TODO|your_|YOUR_|none|null|false|\$\{)[A-Za-z0-9_\-./+=]{12,}['\"]")),
    ("generic API secret assignment", re.compile(r"(?i)\b(?:api[_-]?key|secret[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|password|passwd)\b\s*=\s*(?!<|REDACTED|CHANGEME|changeme|example|dummy|test|TODO|your_|YOUR_|none|null|false|\$\{|\"\"|''|\s*$)[A-Za-z0-9_\-./+=]{16,}(?:\s|$)")),
]

generic_names = {name for name, _ in high_confidence[5:]}
safe_env_names = {'.env.example', '.env.sample', '.env.template', '.env.dist'}
image_exts = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.ico', '.pdf', '.zip', '.gz', '.tgz', '.tar', '.pyc', '.so', '.o', '.a', '.woff', '.woff2', '.ttf', '.eot'}
max_bytes = 2 * 1024 * 1024


def is_binary(data):
    return b"\x00" in data[:8192]


def is_placeholder(value):
    v = value.strip().strip("\"'")
    low = v.lower()
    if not v:
        return True
    if low in {"none", "null", "false", "true", "changeme", "example", "test", "dummy", "todo", "redacted"}:
        return True
    prefixes = ("your_", "your-", "<", "${", "$(", "replace_", "example", "dummy", "test_", "fake", "sample")
    if low.startswith(prefixes):
        return True
    if "example" in low or "placeholder" in low or "changeme" in low:
        return True
    if set(v) <= {"x", "*", ".", "-", "_"}:
        return True
    return False


def should_scan_generic(path):
    base = os.path.basename(path)
    if base in safe_env_names:
        return False
    _, ext = os.path.splitext(base.lower())
    return ext not in image_exts


findings = []
for path in paths:
    try:
        st = os.lstat(path)
    except OSError:
        continue
    if os.path.islink(path):
        findings.append((path, 0, "symlink (cannot safely verify target content)"))
        continue
    if not os.path.isfile(path):
        continue
    if st.st_size > max_bytes:
        findings.append((path, 0, "file too large to safely scan (%d bytes)" % st.st_size))
        continue
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        findings.append((path, 0, "cannot read file for secret scan: %s" % e))
        continue

    binary = is_binary(data)
    if binary:
        text = data.decode("utf-8", errors="ignore")
        scan_generic = False
    else:
        text = data.decode("utf-8", errors="replace")
        scan_generic = should_scan_generic(path)

    for line_no, line in enumerate(text.splitlines(), start=1):
        for name, pattern in high_confidence:
            if name in generic_names and (binary or not scan_generic):
                continue
            match = pattern.search(line)
            if not match:
                continue
            matched = match.group(0)
            if is_placeholder(matched):
                continue
            if "example" in matched.lower() and name not in ("private key material",):
                continue
            if name.startswith("generic API secret"):
                value_match = re.search(r"[:=]\s*['\"]?([^'\"\s]+)", line)
                if value_match and is_placeholder(value_match.group(1)):
                    continue
            findings.append((path, line_no, name))
            break

if findings:
    for path, line_no, name in findings:
        if line_no:
            print("%s:%d: possible %s" % (path, line_no, name))
        else:
            print("%s: %s" % (path, name))
    sys.exit(2)
PY
)"; then
    warn "possible secret/sensitive content detected; refusing to publish:"
    printf '%s\n' "$scan_output" >&2
    die "remove/redact sensitive content before publishing"
  fi
}

scan_staged_for_safety() {
  local -a staged=()
  local path
  while IFS= read -r -d '' path; do
    [ -n "$path" ] || continue
    staged+=("$path")
  done < <(git diff --cached --name-only -z --diff-filter=ACMRT --)

  [ "${#staged[@]}" -gt 0 ] || return 0

  local -a old_candidates=("${CANDIDATES[@]}")
  CANDIDATES=("${staged[@]}")
  check_sensitive_filenames
  CANDIDATES=("${old_candidates[@]}")

  local scan_output=""
  if ! scan_output="$(python3 - "${staged[@]}" <<'PY'
import os
import re
import subprocess
import sys

paths = sys.argv[1:]

high_confidence = [
    ("private key material", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )?PRIVATE KEY-----")),
    ("GitHub token", re.compile(r"\b(?:ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|gho_[A-Za-z0-9]{20,}|ghu_[A-Za-z0-9]{20,}|ghs_[A-Za-z0-9]{20,}|ghr_[A-Za-z0-9]{20,})\b")),
    ("AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("Slack token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("Discord bot token-like value", re.compile(r"\b[MNO][A-Za-z\d_-]{23,}\.[A-Za-z\d_-]{6}\.[A-Za-z\d_-]{27,}\b")),
    ("generic API secret", re.compile(r"(?i)\b(?:api[_-]?key|secret[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|password|passwd)\b\s*[:=]\s*['\"](?!<|REDACTED|CHANGEME|changeme|example|dummy|test|TODO|your_|YOUR_|none|null|false|\$\{)[A-Za-z0-9_\-./+=]{12,}['\"]")),
    ("generic API secret assignment", re.compile(r"(?i)\b(?:api[_-]?key|secret[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|password|passwd)\b\s*=\s*(?!<|REDACTED|CHANGEME|changeme|example|dummy|test|TODO|your_|YOUR_|none|null|false|\$\{|\"\"|''|\s*$)[A-Za-z0-9_\-./+=]{16,}(?:\s|$)")),
]

generic_names = {name for name, _ in high_confidence[5:]}
safe_env_names = {'.env.example', '.env.sample', '.env.template', '.env.dist'}
image_exts = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.ico', '.pdf', '.zip', '.gz', '.tgz', '.tar', '.pyc', '.so', '.o', '.a', '.woff', '.woff2', '.ttf', '.eot'}
max_bytes = 2 * 1024 * 1024


def is_binary(data):
    return b"\x00" in data[:8192]


def is_placeholder(value):
    v = value.strip().strip("\"'")
    low = v.lower()
    if not v:
        return True
    if low in {"none", "null", "false", "true", "changeme", "example", "test", "dummy", "todo", "redacted"}:
        return True
    prefixes = ("your_", "your-", "<", "${", "$(", "replace_", "example", "dummy", "test_", "fake", "sample")
    if low.startswith(prefixes):
        return True
    if "example" in low or "placeholder" in low or "changeme" in low:
        return True
    if set(v) <= {"x", "*", ".", "-", "_"}:
        return True
    return False


def should_scan_generic(path):
    base = os.path.basename(path)
    if base in safe_env_names:
        return False
    _, ext = os.path.splitext(base.lower())
    return ext not in image_exts


result = subprocess.run(["git", "ls-files", "--stage", "-z", "--"] + paths, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
if result.returncode != 0:
    print("cannot inspect staged index: %s" % result.stderr.decode("utf-8", errors="replace").strip())
    sys.exit(2)

index_entries = {}
for entry in result.stdout.split(b"\0"):
    if not entry:
        continue
    try:
        meta, raw_path = entry.split(b"\t", 1)
        mode, oid, stage = meta.split(b" ", 2)
    except ValueError:
        continue
    if stage != b"0":
        continue
    path = raw_path.decode("utf-8", errors="surrogateescape")
    index_entries[path] = (mode.decode("ascii", errors="replace"), oid.decode("ascii", errors="replace"))

findings = []
for path in paths:
    entry = index_entries.get(path)
    if entry is None:
        continue
    mode, oid = entry
    if mode == "120000":
        findings.append((path, 0, "symlink in staged content (cannot safely verify target content)"))
        continue
    if mode == "160000":
        findings.append((path, 0, "gitlink/submodule entry is not supported for safe publish"))
        continue

    blob_result = subprocess.run(["git", "cat-file", "blob", oid], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if blob_result.returncode != 0:
        findings.append((path, 0, "cannot read staged blob for secret scan"))
        continue
    data = blob_result.stdout
    if len(data) > max_bytes:
        findings.append((path, 0, "staged file too large to safely scan (%d bytes)" % len(data)))
        continue

    binary = is_binary(data)
    if binary:
        text = data.decode("utf-8", errors="ignore")
        scan_generic = False
    else:
        text = data.decode("utf-8", errors="replace")
        scan_generic = should_scan_generic(path)

    for line_no, line in enumerate(text.splitlines(), start=1):
        for name, pattern in high_confidence:
            if name in generic_names and (binary or not scan_generic):
                continue
            match = pattern.search(line)
            if not match:
                continue
            matched = match.group(0)
            if is_placeholder(matched):
                continue
            if "example" in matched.lower() and name not in ("private key material",):
                continue
            if name.startswith("generic API secret"):
                value_match = re.search(r"[:=]\s*['\"]?([^'\"\s]+)", line)
                if value_match and is_placeholder(value_match.group(1)):
                    continue
            findings.append((path, line_no, name))
            break

if findings:
    for path, line_no, name in findings:
        if line_no:
            print("%s:%d: possible %s" % (path, line_no, name))
        else:
            print("%s: %s" % (path, name))
    sys.exit(2)
PY
)"; then
    warn "staged content safety scan failed; refusing to publish:"
    printf '%s\n' "$scan_output" >&2
    die "remove/redact unsafe staged content before publishing (index was staged but no commit/push was made)"
  fi
}

main() {
  if [ "$#" -ne 1 ]; then
    usage
    exit 2
  fi

  local commit_message="$1"
  if [ -z "${commit_message// }" ]; then
    die "commit message must not be empty"
  fi

  require_cmd git
  require_cmd python3

  check_git_state

  BRANCH="$(resolve_branch)"
  [ "$BRANCH" != "main" ] || die "publishing from 'main' is refused; use a feature/worktree branch"

  local upstream_info remote remote_branch
  upstream_info="$(resolve_upstream "$BRANCH")"
  UPSTREAM="$(printf '%s' "$upstream_info" | cut -f1)"
  remote="$(printf '%s' "$upstream_info" | cut -f2)"
  remote_branch="$(printf '%s' "$upstream_info" | cut -f3)"
  [ "$remote_branch" != "main" ] || die "configured upstream target '$UPSTREAM' points to 'main'; refusing to publish"

  local toplevel
  toplevel="$(git rev-parse --show-toplevel)"
  [ -n "$toplevel" ] && [ -d "$toplevel" ] || die "unable to determine worktree root"
  cd "$toplevel"

  local has_local_changes=1
  if ! show_status; then
    has_local_changes=0
  fi

  if [ "$has_local_changes" -eq 0 ]; then
    if git rev-parse --verify --quiet "@{upstream}" >/dev/null 2>&1; then
      local ahead
      ahead="$(git rev-list --count "@{upstream}..HEAD" 2>/dev/null || echo 0)"
      if [ "${ahead:-0}" -gt 0 ]; then
        info "no local changes, but branch is ahead of upstream by $ahead commit(s); pushing existing commits..."
        revalidate_upstream "$remote" "$remote_branch"
        git push "$remote" "HEAD:$remote_branch"
        info "push completed successfully"
        info "note: a successful push does not mean merge or deploy"
      fi
    else
      info "no local changes and upstream tracking ref is unavailable; nothing to publish"
    fi
    exit 0
  fi

  collect_candidate_files
  check_sensitive_filenames

  info "running git diff --check (staged and unstaged)..."
  local diff_check_failed=0
  if ! git diff --check -- >&2; then
    diff_check_failed=1
  fi
  if ! git diff --cached --check -- >&2; then
    diff_check_failed=1
  fi
  if [ "$diff_check_failed" -ne 0 ]; then
    die "git diff --check failed; fix whitespace/conflict-marker issues before publishing"
  fi

  info "scanning changed files for obvious secrets..."
  scan_content_for_secrets

  check_git_state
  BRANCH="$(resolve_branch)"
  [ "$BRANCH" != "main" ] || die "publishing from 'main' is refused; use a feature/worktree branch"

  info "staging changes from current worktree..."
  git add -A -- .

  if git diff --cached --quiet --; then
    info "no staged changes after staging; nothing to commit"
    exit 0
  fi

  info "verifying staged content (filename/path/symlink/secret scan)..."
  scan_staged_for_safety

  info "running git diff --check on staged content..."
  if ! git diff --cached --check -- >&2; then
    die "git diff --check failed on staged content; fix issues before publishing (index was staged but no commit/push was made)"
  fi

  revalidate_upstream "$remote" "$remote_branch"

  info "creating commit..."
  git commit -m "$commit_message"

  revalidate_upstream "$remote" "$remote_branch"

  info "pushing current branch to configured upstream..."
  git push "$remote" "HEAD:$remote_branch"

  info "push completed successfully"
  info "note: a successful push does not mean merge or deploy"
}

main "$@"

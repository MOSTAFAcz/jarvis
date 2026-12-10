#!/usr/bin/env bash
set -euo pipefail

EXPECTED_ARGS=37

fail() {
  printf 'rollback verification failed: %s\n' "$*" >&2
  exit 1
}

info() {
  printf '%s\n' "$*"
}

unit_path() {
  printf '%s/%s.service' "$unit_dir" "$1"
}

decode_arg() {
  if [[ "$1" == "__EMPTY__" ]]; then
    printf ''
  else
    printf '%s' "$1"
  fi
}

validate_abs_path() {
  local name="$1" value="$2"
  [[ -n "$value" ]] || fail "$name is empty"
  [[ "$value" == /* ]] || fail "$name must be absolute"
  [[ "$value" != *".."* ]] || fail "$name contains '..'"
  [[ "$value" != *$'\n'* ]] || fail "$name contains a newline"
  [[ "$value" != *" "* ]] || fail "$name contains whitespace"
}

validate_optional_abs_path() {
  local name="$1" value="$2"
  [[ -z "$value" ]] || validate_abs_path "$name" "$value"
}

validate_bool() {
  local name="$1" value="$2"
  [[ "$value" == "0" || "$value" == "1" ]] || fail "$name must be 0 or 1"
}

verify_unit_file_hash() {
  local path="$1" expected="$2" name="$3"
  if [[ -n "$expected" ]]; then
    printf '%s  %s\n' "$expected" "$path" | sha256sum -c - >/dev/null || fail "$name unit checksum mismatch"
  fi
}

unit_exists_on_disk() {
  [[ -f "$(unit_path "$1")" ]]
}

unit_known_to_systemd() {
  systemctl cat "$1" >/dev/null 2>&1
}

stop_unit() {
  local unit="$1"
  if unit_known_to_systemd "$unit"; then
    systemctl stop "$unit"
    systemctl reset-failed "$unit" >/dev/null 2>&1 || true
    if systemctl is-active --quiet "$unit" 2>/dev/null; then
      fail "$unit is still active before restore"
    fi
  fi
}

apply_unit_state() {
  local unit="$1" enabled="$2" active="$3"
  unit_exists_on_disk "$unit" || return 0
  if [[ "$enabled" == "enabled" ]]; then
    systemctl enable "$unit" >/dev/null
  elif [[ "$enabled" == "disabled" || "$enabled" == "missing" ]]; then
    systemctl disable "$unit" >/dev/null
  else
    fail "unknown enabled state for $unit: $enabled"
  fi
  if [[ "$active" == "active" ]]; then
    systemctl start "$unit" >/dev/null
  elif [[ "$active" == "inactive" || "$active" == "missing" ]]; then
    systemctl stop "$unit" >/dev/null 2>&1 || true
    systemctl reset-failed "$unit" >/dev/null 2>&1 || true
  else
    fail "unknown active state for $unit: $active"
  fi
}

verify_unit_state() {
  local unit="$1" expected_exists="$2" expected_enabled="$3" expected_active="$4" expected_sha="$5"
  local path actual_enabled
  path="$(unit_path "$unit")"
  if [[ "$expected_exists" != "yes" ]]; then
    [[ ! -e "$path" ]] || fail "$unit unit still present"
    if unit_known_to_systemd "$unit"; then
      fail "$unit is still known to systemd"
    fi
    return 0
  fi
  [[ -f "$path" ]] || fail "$unit unit missing"
  actual_enabled="$(systemctl is-enabled "$unit" 2>/dev/null || true)"
  [[ -n "$actual_enabled" ]] || actual_enabled="unknown"
  [[ "$actual_enabled" == "$expected_enabled" ]] || fail "$unit enabled=$actual_enabled expected=$expected_enabled"
  if [[ "$expected_active" == "active" ]]; then
    systemctl is-active --quiet "$unit" || fail "$unit is not active"
  else
    if systemctl is-active --quiet "$unit"; then
      fail "$unit is active"
    fi
  fi
  verify_unit_file_hash "$path" "$expected_sha" "$unit"
}

verify_database() {
  python3 - "$data_dir/jarvis.db" "$pre_db_version" "$pre_db_phase" "$pre_db_integrity" "$pre_migrations" "$app_dir" <<'PY'
import os
import sqlite3
import sys

path, expected_version, expected_phase, expected_integrity, migrations, app_dir = sys.argv[1:7]
connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
actual_version = str(connection.execute("PRAGMA user_version").fetchone()[0])
actual_integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
row = connection.execute("SELECT value FROM app_meta WHERE key = 'schema_phase'").fetchone()
actual_phase = str(row[0]) if row else "unknown"
connection.close()
migration_dir = os.path.join(app_dir, "src", "jarvis", "database", "migrations")
actual_migrations = sorted(name for name in os.listdir(migration_dir) if name.endswith(".sql"))
expected_migrations = sorted(name for name in migrations.split(",") if name)
if actual_version != expected_version:
    raise SystemExit(f"rollback mismatch: db version {actual_version} != {expected_version}")
if actual_phase != expected_phase:
    raise SystemExit(f"rollback mismatch: phase {actual_phase} != {expected_phase}")
if actual_integrity != expected_integrity:
    raise SystemExit(f"rollback mismatch: integrity {actual_integrity} != {expected_integrity}")
if actual_migrations != expected_migrations:
    raise SystemExit(
        f"rollback mismatch: migrations {actual_migrations} != {expected_migrations}"
    )
PY
}

verify_health() {
  [[ "$pre_main_active" == "active" ]] || return 0
  set -a
  . "$config_dir/jarvis.env"
  set +a
  local healthy=0
  local _
  for _ in {1..30}; do
    if curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/health" >/dev/null && \
       curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/status" >/dev/null; then
      healthy=1
      break
    fi
    sleep 1
  done
  [[ "$healthy" == "1" ]] || fail "health/status failed after rollback"
  curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/health" >/dev/null
  curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/status" >/dev/null
}

restore_unit_files() {
  local main_path discord_path
  main_path="$(unit_path "$main_service")"
  [[ "$pre_main_exists" == "yes" ]] || fail "previous main unit was not present"
  [[ -f "$main_unit_backup" ]] || fail "main unit backup missing"
  install -m 0644 "$main_unit_backup" "$main_path"
  verify_unit_file_hash "$main_path" "$pre_main_unit_sha" main

  discord_path="$(unit_path "$discord_service")"
  if [[ "$pre_discord_exists" == "yes" ]]; then
    [[ -f "$discord_unit_backup" ]] || fail "Discord unit backup missing"
    install -m 0644 "$discord_unit_backup" "$discord_path"
    verify_unit_file_hash "$discord_path" "$pre_discord_unit_sha" discord
  else
    if unit_known_to_systemd "$discord_service"; then
      systemctl disable "$discord_service" >/dev/null 2>&1 || true
      systemctl stop "$discord_service" >/dev/null 2>&1 || true
    fi
    rm -f "$discord_path"
    systemctl reset-failed "$discord_service" >/dev/null 2>&1 || true
  fi
  systemctl daemon-reload
}

restore_directory() {
  local live="$1" staged="$2" recovery="$3" name="$4"
  [[ -d "$staged" ]] || fail "backup is missing $name"
  if [[ -e "$live" ]]; then
    [[ ! -e "$recovery" ]] || fail "recovery path already exists: $recovery"
    mv "$live" "$recovery"
  fi
  mv "$staged" "$live"
}

verify_archive_members() {
  local archive="$1"
  local entry
  while IFS= read -r entry; do
    entry="${entry%/}"
    case "$entry" in
      opt/jarvis|opt/jarvis/*|etc/jarvis|etc/jarvis/*|var/lib/jarvis|var/lib/jarvis/*)
        ;;
      "etc/systemd/system/${main_service}.service"|"etc/systemd/system/${discord_service}.service")
        ;;
      *)
        fail "backup contains unexpected path: $entry"
        ;;
    esac
    [[ "$entry" != *".."* ]] || fail "backup contains unsafe path: $entry"
  done < <(tar -tzf "$archive")
}

[[ $# -eq $EXPECTED_ARGS ]] || fail "expected $EXPECTED_ARGS state arguments, got $#"

state=("$@")
backup_dir="$(decode_arg "${state[0]}")"
backup_name="$(decode_arg "${state[1]}")"
phase="$(decode_arg "${state[2]}")"
main_service="$(decode_arg "${state[3]}")"
discord_service="$(decode_arg "${state[4]}")"
unit_dir="$(decode_arg "${state[5]}")"
main_unit_backup="$(decode_arg "${state[6]}")"
discord_unit_backup="$(decode_arg "${state[7]}")"
app_dir="$(decode_arg "${state[8]}")"
data_dir="$(decode_arg "${state[9]}")"
config_dir="$(decode_arg "${state[10]}")"
next_release="$(decode_arg "${state[11]}")"
prev_release="$(decode_arg "${state[12]}")"
upload_dir="$(decode_arg "${state[13]}")"
backup_created="$(decode_arg "${state[14]}")"
services_stopped="$(decode_arg "${state[15]}")"
staged="$(decode_arg "${state[16]}")"
migration_started="$(decode_arg "${state[17]}")"
migration_completed="$(decode_arg "${state[18]}")"
code_swap_started="$(decode_arg "${state[19]}")"
code_swapped="$(decode_arg "${state[20]}")"
units_updated="$(decode_arg "${state[21]}")"
health_checked="$(decode_arg "${state[22]}")"
discord_configured="$(decode_arg "${state[23]}")"
deployment_committed="$(decode_arg "${state[24]}")"
pre_main_exists="$(decode_arg "${state[25]}")"
pre_main_enabled="$(decode_arg "${state[26]}")"
pre_main_active="$(decode_arg "${state[27]}")"
pre_main_unit_sha="$(decode_arg "${state[28]}")"
pre_discord_exists="$(decode_arg "${state[29]}")"
pre_discord_enabled="$(decode_arg "${state[30]}")"
pre_discord_active="$(decode_arg "${state[31]}")"
pre_discord_unit_sha="$(decode_arg "${state[32]}")"
pre_db_version="$(decode_arg "${state[33]}")"
pre_db_phase="$(decode_arg "${state[34]}")"
pre_db_integrity="$(decode_arg "${state[35]}")"
pre_migrations="$(decode_arg "${state[36]}")"

validate_abs_path backup_dir "$backup_dir"
validate_abs_path app_dir "$app_dir"
validate_abs_path data_dir "$data_dir"
validate_abs_path config_dir "$config_dir"
validate_abs_path unit_dir "$unit_dir"
validate_optional_abs_path main_unit_backup "$main_unit_backup"
validate_optional_abs_path discord_unit_backup "$discord_unit_backup"
validate_optional_abs_path next_release "$next_release"
validate_optional_abs_path prev_release "$prev_release"
validate_optional_abs_path upload_dir "$upload_dir"
[[ "$main_service" =~ ^[a-z0-9@_.-]+$ ]] || fail "invalid main service name"
[[ "$discord_service" =~ ^[a-z0-9@_.-]+$ ]] || fail "invalid Discord service name"
[[ "$backup_name" =~ ^[A-Za-z0-9TZ:+-]+$ ]] || fail "invalid backup name"
[[ "$pre_main_exists" == "yes" || "$pre_main_exists" == "no" ]] || fail "invalid pre_main_exists"
[[ "$pre_discord_exists" == "yes" || "$pre_discord_exists" == "no" ]] || fail "invalid pre_discord_exists"
validate_bool backup_created "$backup_created"
validate_bool services_stopped "$services_stopped"
validate_bool staged "$staged"
validate_bool migration_started "$migration_started"
validate_bool migration_completed "$migration_completed"
validate_bool code_swap_started "$code_swap_started"
validate_bool code_swapped "$code_swapped"
validate_bool units_updated "$units_updated"
validate_bool health_checked "$health_checked"
validate_bool discord_configured "$discord_configured"
validate_bool deployment_committed "$deployment_committed"

info "rollback phase=$phase backup_created=$backup_created migration_started=$migration_started code_swapped=$code_swapped units_updated=$units_updated"

if [[ "$backup_created" != "1" ]]; then
  stop_unit "$main_service"
  stop_unit "$discord_service"
  apply_unit_state "$main_service" "$pre_main_enabled" "$pre_main_active"
  if [[ "$pre_discord_exists" == "yes" ]]; then
    apply_unit_state "$discord_service" "$pre_discord_enabled" "$pre_discord_active"
  else
    if [[ -e "$(unit_path "$discord_service")" ]]; then
      if unit_known_to_systemd "$discord_service"; then
        systemctl disable "$discord_service" >/dev/null 2>&1 || true
        systemctl stop "$discord_service" >/dev/null 2>&1 || true
      fi
      rm -f "$(unit_path "$discord_service")"
    fi
    systemctl daemon-reload
  fi
  verify_unit_state "$main_service" "$pre_main_exists" "$pre_main_enabled" "$pre_main_active" "$pre_main_unit_sha"
  verify_unit_state "$discord_service" "$pre_discord_exists" "$pre_discord_enabled" "$pre_discord_active" "$pre_discord_unit_sha"
  verify_database
  verify_health
  info "service_state_verified main=$pre_main_active discord=$pre_discord_active"
  exit 0
fi

[[ -d "$backup_dir" ]] || fail "backup directory missing: $backup_dir"
[[ -f "$backup_dir/predeploy.tar.gz" ]] || fail "predeploy archive missing"
[[ -f "$backup_dir/predeploy.tar.gz.sha256" ]] || fail "predeploy checksum missing"
(
  cd "$backup_dir"
  sha256sum -c predeploy.tar.gz.sha256
) || fail "predeploy checksum verification failed"
verify_archive_members "$backup_dir/predeploy.tar.gz"

if [[ "$pre_main_exists" == "yes" ]]; then
  [[ -f "$main_unit_backup" ]] || fail "main unit backup missing"
  verify_unit_file_hash "$main_unit_backup" "$pre_main_unit_sha" main
fi
if [[ "$pre_discord_exists" == "yes" ]]; then
  [[ -f "$discord_unit_backup" ]] || fail "Discord unit backup missing"
  verify_unit_file_hash "$discord_unit_backup" "$pre_discord_unit_sha" discord
fi

stage_dir="$(mktemp -d "$backup_dir/rollback-stage.XXXXXX")"
tar -C "$stage_dir" -xzf "$backup_dir/predeploy.tar.gz"
stage_base="${stage_dir}"
stage_suffix="opt/jarvis"
stage_app="${stage_base}/${stage_suffix}"
stage_suffix="var/lib/jarvis"
stage_data="${stage_base}/${stage_suffix}"
stage_suffix="etc/jarvis"
stage_config="${stage_base}/${stage_suffix}"

restore_all=0
if [[ "$migration_started" == "1" || "$migration_completed" == "1" || \
      "$code_swap_started" == "1" || "$code_swapped" == "1" || \
      "$units_updated" == "1" || "$discord_configured" == "1" ]]; then
  restore_all=1
fi

if [[ "$restore_all" == "1" ]]; then
  [[ -d "$stage_app" ]] || fail "backup is missing opt/jarvis"
  [[ -d "$stage_data" ]] || fail "backup is missing var/lib/jarvis"
  [[ -d "$stage_config" ]] || fail "backup is missing etc/jarvis"
fi

stop_unit "$main_service"
stop_unit "$discord_service"

recovery_suffix="rollback-${backup_name}"
recovery_app="${app_dir}.${recovery_suffix}"
recovery_data="${data_dir}.${recovery_suffix}"
recovery_config="${config_dir}.${recovery_suffix}"

if [[ "$restore_all" == "1" ]]; then
  restore_directory "$app_dir" "$stage_app" "$recovery_app" "opt/jarvis"
  restore_directory "$data_dir" "$stage_data" "$recovery_data" "var/lib/jarvis"
  restore_directory "$config_dir" "$stage_config" "$recovery_config" "etc/jarvis"
else
  info "no code, database or configuration mutation detected; restoring services only"
fi

restore_unit_files
apply_unit_state "$main_service" "$pre_main_enabled" "$pre_main_active"
if [[ "$pre_discord_exists" == "yes" ]]; then
  apply_unit_state "$discord_service" "$pre_discord_enabled" "$pre_discord_active"
fi

verify_unit_state "$main_service" "$pre_main_exists" "$pre_main_enabled" "$pre_main_active" "$pre_main_unit_sha"
verify_unit_state "$discord_service" "$pre_discord_exists" "$pre_discord_enabled" "$pre_discord_active" "$pre_discord_unit_sha"
verify_database
verify_health

rm -rf "$stage_dir"
info "rollback_verified db_version=$pre_db_version phase=$pre_db_phase main=$pre_main_active discord=$pre_discord_active"

# Raspberry Pi deployment rehearsal checklist (operator-run; historical M6.1.11 template)

Purpose: first **controlled, supervised** rehearsal on a real Pi. **This repo is prepared locally only.** Do **not** run any Pi SSH/deploy commands from this assistant session; the operator runs them on an approved machine with network access to the Pi. Branch and script details below are updated for M7–M8.2.5; the filename keeps the historical M6.1.11 identifier.

## Safety (non-negotiable)
- No production deploy without approved maintenance window + off-Pi backup copy verified.
- Read-only first. Markers: **[READ-ONLY]** vs **[MUTATES PI]**.
- Explicit approval before **any [MUTATES PI]** action and before `deploy.sh` run.
- Never paste secrets into chat/logs. Secrets live on Pi (`/etc/jarvis/jarvis.env`, key at `JARVIS_GITHUB_PRIVATE_KEY_PATH`).
- Do **not** modify sudoers or user permissions. Do **not** enable passwordless/broad sudo.

## 0) Pre-rehearsal checklist (must be true)
**Repository (local, this machine):** on branch `feature/m7-incident-analysis` or another explicitly approved deploy branch, tracked tree clean for the intended deploy commit (note commit SHA). `deploy/deploy.sh`, `deploy/README.md`, `deploy/jarvis.service` reviewed. Tests/lint/syntax previously green on this tree (record results you ran). No master/main changes.

**Operator environment:** `ssh` to `PI_HOST` works interactively with a TTY so sudo prompts can be answered. The script uses interactive `sudo` over SSH (`ssh -t`) and does **not** use `sudo -n`; if a prompt cannot be answered, deployment fails closed. Have off-Pi storage ready.

**Pi (observed context):** Debian 13/Trixie aarch64, Python 3.13, `jarvis` user present. Backup dir `/var/backups/jarvis` root-owned `0700` (script creates). Service name `jarvis`.

## 1) Read-only preflight on Pi — **[READ-ONLY]**
```bash
hostnamectl; uname -m
cat /etc/os-release | sed -n '1,8p'
python3 --version
python3 -c 'import ensurepip; print("ensurepip ok")'
id jarvis; getent group jarvis
command -v rsync tar curl systemctl fuser || true
systemctl is-active jarvis || true
systemctl status jarvis --no-pager | sed -n '1,60p'
```
Record: OS/version, arch, Python, whether `fuser` exists, service active state.

## 2) Paths/permissions sanity on Pi — **[READ-ONLY]**
```bash
stat -c '%U:%G %a %n' /opt/jarvis 2>&1 | sed -n '1,2p'
stat -c '%U:%G %a %n' /var/lib/jarvis
stat -c '%U:%G %a %n' /etc/jarvis
ls -la /etc/jarvis/jarvis.env /etc/jarvis/config.toml 2>&1 | sed -n '1,5p'
```
Expected: `/opt/jarvis`, `/var/lib/jarvis` often `jarvis:jarvis 755` (script accepts 750 or 755). `/etc/jarvis` typically `root:jarvis 750`. Env/config readable by `jarvis` per deploy checks.

## 3) Local go/no-go before touching Pi — **[READ-ONLY]**
- `git log -1 --oneline` and note SHA; confirm clean tree.
- Confirm you will run from the repo root that matches that SHA.
- `export PI_HOST=<pi-host>; export JARVIS_DEPLOY_CONFIRM=DEPLOY` **only immediately before** the deploy command (do not export earlier in shared shells).

## 4) Sudo approach (do not change Pi) — **[READ-ONLY guidance]**
- `deploy.sh` uses **interactive** `sudo` over SSH (`ssh -t`) and does **not** use `sudo -n`. You will be prompted for the Pi sudo password in your terminal when needed. **Never** type passwords into files, env vars, logs, or chat. Do **not** add sudoers or passwordless rules.
- If a prompt cannot be answered (no TTY / non-interactive shell), the deploy fails closed. Prefer running from an interactive terminal.

## 5) Deployment (explicit approval) — **[MUTATES PI]**
From repo root (clean, correct SHA):
```bash
PI_HOST=<pi-host> JARVIS_DEPLOY_CONFIRM=DEPLOY JARVIS_DISCORD_START=false ./deploy/deploy.sh
```
Script behavior (current): stops `jarvis.service` and any installed `jarvis-discord.service`, **verifies inactive and not failed**; best-effort `fuser` on `jarvis.db*` if present (aborts if held). Backs up to `/var/backups/jarvis/<UTC timestamp>/` with `predeploy.tar.gz` (0600), `predeploy.tar.gz.sha256` (0600), optional unit backups for both services (0600). Stages to `/opt/jarvis.next-<ts>`, installs deps with `--prefer-binary` (wheel evidence was collected separately with `--only-binary=:all:`), runs migration/validation against live DB via staged venv (**DB may be migrated to v7 during this step**), swaps to `/opt/jarvis` (prev at `/opt/jarvis.prev-<ts>`), installs both units, enables/starts `jarvis.service`, and checks `systemctl is-active`, `http://127.0.0.1:<port>/health`, `/status`. Only after main health passes does it apply the Discord policy: `JARVIS_DISCORD_START=false` (default) disables `jarvis-discord.service` and verifies `disabled`/`inactive`; `true` enables and starts it and verifies `enabled`/`active`.

If it aborts: stop, preserve logs/output, follow Section 7 using the backup dir printed by the script.

## 6) Post-deploy verification — **[READ-ONLY checks]** (on Pi or via SSH commands you run)
```bash
systemctl status jarvis --no-pager | sed -n '1,80p'
curl -fsS http://127.0.0.1:8000/health
curl -fsS http://127.0.0.1:8000/status
systemctl is-enabled jarvis-discord.service || true
systemctl is-active jarvis-discord.service || true
```
For the default `JARVIS_DISCORD_START=false` rehearsal, the last two commands must report `disabled` and `inactive`; for explicit opt-in with `true`, they must report `enabled` and `active`. Optional (operator, read-only): check DB integrity/version consistent with README expectations (do not expose secrets).

## 7) Rollback / recovery — **[MUTATES PI]** (approval required)
Use backup from the same rehearsal timestamp (authoritative). On Pi:
```bash
sudo systemctl stop jarvis
sudo sha256sum -c /var/backups/jarvis/<TS>/predeploy.tar.gz.sha256
sudo tar -C / -xzf /var/backups/jarvis/<TS>/predeploy.tar.gz
sudo chown -R jarvis:jarvis /opt/jarvis
sudo systemctl daemon-reload
sudo systemctl start jarvis
```
If unit was replaced and backup exists: restore `systemd-jarvis-<TS>.service.bak` to `/etc/systemd/system/jarvis.service`, `chmod 0644`, `daemon-reload`. **Never run old app code against a DB migrated to a newer schema** unless you restored a coherent backup set (tar includes DB snapshot from before that deploy’s migration impact only as captured at backup time—script backs up then migrates; treat post-migration failure as high risk and prefer full restore from the same backup tar). Interrupted runs: inspect `/opt/jarvis.next-*`, `/opt/jarvis.prev-*`, latest `/var/backups/jarvis/<TS>/`; remove orphan staging only after confirming backup integrity.

## 8) Off-Pi backup copy — **[MUTATES PI only to read/copy files you already have]**
After successful backup creation (script) copy off-Pi immediately:
- `/var/backups/jarvis/<TS>/predeploy.tar.gz`
- `/var/backups/jarvis/<TS>/predeploy.tar.gz.sha256`
- `/var/backups/jarvis/<TS>/systemd-jarvis-<TS>.service.bak` (if present)

Verify checksum on the copied file off-Pi.

## Approval summary
Any **[MUTATES PI]**, changes to `/etc/jarvis` secrets/config, or any sudo/permission changes require explicit approval. No sudoers changes.
# PROJECT STATUS

Last verified: 2026-12-15 (local only; no Pi access).

## Základní stav

| Položka | Stav |
|---|---|
| Worktree / branch | `/tmp/wp14-staging`, branch `wp/13-production-stabilization` (base `a66bf71` = notification fix + WP-12) |
| Main baseline | `a66bf71` (notification fix schema 11 + WP-12 web monitoring) |
| WP-13/WP-14 commits | **None** (uncommitted working-tree changes only; no commit/push without explicit approval) |
| Schema (this worktree) | 12 (`user_version=12`, `app_meta.schema_phase='12'`) via migrations 001–012 incl. `012_infra_monitoring.sql` (WP-14). Main remains at schema 11. |
| Lokální testy (worktree) | `bash -n deploy/deploy.sh` OK; `.venv/bin/python -m ruff check src tests` OK; `git diff --check` OK; `PYTHONPATH=/tmp/wp14-staging/src /home/chlup/jarvis/.venv/bin/python -m pytest -q` → **581 passed, 1 warning** (StarletteDeprecationWarning), exit 0 |
| Raspberry Pi | NOT verified. SSH `chlup@jarvis` failed (`Permission denied (publickey,password)`); no live checks, no deploy/restart, no production config change. |
| Externí API / secrets | No live GitHub/Discord/Ollama calls. No real credentials added. |

## Co je hotové (lokálně v tomto worktree)

- WP-12 web monitoring baseline present from main (schema 11, read-only `/web/admin`, worker/pipeline, outbox integration).
- **WP-13 production stabilization (docs/verification only):** stale schema/deploy docs reconciled to schema 12 chain; added `docs/project/WP-13_PRODUCTION_STABILIZATION.md`; local gates run.
- **WP-14 server/network monitoring (local, not deployed):** additive migration `012_infra_monitoring.sql`; `jarvis.infra_monitoring` package (host/TCP/DNS/ICMP/systemd-service probes, threshold evaluation, dedupe/outbox findings, lease-safe worker, bootstrap, retention); read-only local admin API `/infra/admin/*`; config/env validation; lifecycle wiring; deploy script/README updated for schema 12. Feature is default OFF.

## Migration conflict (critical)

- This worktree adds `src/jarvis/database/migrations/012_infra_monitoring.sql` (schema phase 12, infra tables).
- Branch `fix/notification-escalation-idempotency` (`a66bf71`, awaiting push approval) adds `011_notification_delivery_priority.sql` (schema phase 11, notification delivery priority/idempotency).
- **Both cannot be merged unchanged.** Sequential plan: merge notification fix as 011 first (already on its branch, 514 tests passed); then WP-14 is already rebased as 012 (this worktree). Preserve both migration files/histories; never overwrite either.

## Open / blocked

- Pi production verification blocked (no SSH creds).
- Notification escalation fix not pushed/merged (awaiting explicit approval).
- WP-14/WP-13 work not committed (awaiting explicit approval).
- Technické logy 30 dní: policy only, no automated rotation.
- Discord exactly-once not guaranteed.

## Co je hotové v kódu

- GitHub webhook ingestion, HMAC, body limits, trusted origins, GitHub App auth, read-only API client.
- Durable GitHub queue s lease/claim/retry/heartbeat/dead-letter a admin endpointy.
- Lokální Ollama incident analýza s prompt-injection obranou a strict JSON validací.
- Notification outbox, P1/P2/P3, dedupe, cooldown, eskalace, retry a ACK.
- Samostatný Discord text bot s allowlistovaným ACK, cursor/claim a reconciliation.
- Migrace 001–012 a deploy šablony/systemd units s testy rollbacku a safety.
- M8.2.5 reliability opravy v kódu a testech.
- Doménová DB retence: GitHub events 180 dní, notifikace 90 dní, infra monitoring 90 dní, audit bez mazání, ochrana rozpracovaných.
- Disabled-by-default retention maintenance runner a systemd šablony; timer není nainstalovaný ani aktivovaný.

## WP-09 – provedené opravy

- **Kritický blocker:** `jarvis.maintenance.retention` importoval neexistující `retention_cleanup_github_events()` z `github/repository.py`. Doplněno v `1553adb`; testy `tests/test_retention_maintenance.py` 14/14 a import vrací `180 90`.
- **Settings:** validace se vynucuje při konstrukci i `dataclasses.replace()` (`883fa09`).
- **Lifespan:** worker se zastaví při selhání startu (`7f67ea4`).
- **Přenositelnost testů:** odstraněny hostitelské absolutní cesty (`265a750`); čistý checkout prošel.
- **Discord/migrace:** doplněny HTTP request construction testy a mid-failure test migrace 007 se zachováním dat (`46dd2dc`).
- **Dokumentace:** opraven README interaktivní sudo, deploy README `.venv.next-<timestamp>`, health popis, SQL stavy, WP-08 naming a retention policy (`410fe07`, `5e0b01d`).
- **Playbook:** `AGENTS.md`, `00`–`09`, `ADR.md` a tento status sjednoceny s aktuálním stavem.

## WP-07A – Security & Data Integrity Remediation (audit P1)

- **WP-07A-1 (hotovo, commit `b711bac`)** – `retention_cleanup_notifications()` chrání `QUEUED` i `PROCESSING` deliveries, rozhodnutí i mazání běží v jedné `BEGIN IMMEDIATE` transakci, `notification_audit` se nikdy nemaže.
- **WP-07A-2 (hotovo, commit `8e71821`)** – souběžná inicializace DB je serializována v migrátoru; `BEGIN IMMEDIATE`, re-check `user_version`, WAL retry; ověřeno deterministickými testy.
- **WP-07A-3 (hotovo, commit `e7b1037`; doplněno ve WP-09 `1553adb`)** – runner je defaultně vypnutý, chrání pending/in-progress a audit. Původní commit sám o sobě neobsahoval GitHub cleanup funkci, takže HEAD byl při importu nefunkční; WP-09 to opravil a otestoval.

## Retenční politika

- **Audit:** `github_audit` a `notification_audit` a `infra_audit` se automaticky nemažou.
- **GitHub:** `github_events` 180 dní; související joby/analýzy se nemažou, pokud jsou `queued`/`running`.
- **Notifikace:** 90 dní; `queued`/`processing` deliveries se chrání.
- **Infra monitoring:** 90 dní; `infra_checks`/`infra_findings` se čistí analogicky.
- **Technické logy:** schválená politika 30 dní; rotace je mimo DB a **není automatizovaná** retention runnerem. To zůstává otevřené provozní riziko.
- **Aktivace:** timer i `JARVIS_RETENTION_ENABLED` jsou vypnuté; žádné automatické mazání neběží.

## Co není hotové

- Web monitoring (done in main, Pi not verified).
- Server/network monitoring (implemented locally, default OFF, Pi not verified; migration conflict unresolved).
- TTS/Piper, hlasový výstup/vstup, obousměrná hlasová komunikace.
- Telefonní hovory.
- Akcie, trhy, zprávy.
- Automatické opravy produkce a automatické obchodování; záměrně mimo rozsah.
- Skutečný Pi deploy a Pi rehearsál.

## Playbook a stav balíčků

`AGENTS.md`, `docs/project/00`–`09`, `ADR.md` a tento status jsou commitnuté. Playbook `WP-08` znamená Communication and Voice; uživatelský WP-08 deployment rehearsal je evidován zde a v `07`.

| Balíček | Dokumentace | Praktický úkol |
|---|---|---|
| WP-01 Vize a rozsah | hotovo | Dokončeno 2026-11-29 |
| WP-02 Architektura | hotovo | Dokončeno 2026-11-29 |
| WP-03 Roadmapa | hotovo | Dokončeno 2026-11-29 |
| WP-04 Development | hotovo | Změny commitnuty ve WP-09 (`883fa09`, `7f67ea4`, `265a750`) |
| WP-05 Testing | hotovo | Mezery 2–5 pokryty; baseline 403 passed |
| WP-06 Security | hotovo | Kontroly a WP-09 validační záznam v docs |
| WP-07 Deployment | hotovo (lokálně + WP-11A sandbox hardening) | Lokální rehearsal 50/50 PASS; WP-11A změny ověřeny v izolovaném sandboxu; reálný Pi rehearsál/deploy nezačat |
| WP-08 Communication | hotovo | Text a Discord hotové; hlas pouze navržen |
| WP-09 Operations | hotovo | Runbooky opraveny; chybí reálná Pi zkušenost |
| WP-13 Production Stabilization | docs/verification only | Lokalní gates OK, Pi blocked |
| WP-14 Server/Network Monitoring | implementováno lokálně | default OFF, netestováno na Pi; migrační konflikt nevyřešen |

## Architektonická rozhodnutí WP-02

- ADR-001: tenké core, domény oddělené, žádný plugin registry.
- ADR-002: notification outbox jako jediný integrační bod pro zdroje i kanály.
- ADR-003: doménově specifické tabulky a migrace, žádná polymorfní data.
- ADR-004: hlasový kanál až po adapter filteru a bezpečnostním review.
- ADR-005: dvě trvalé služby; retenční maintenance je neaktivní one-shot template, nový proces vyžaduje schválení.

## Rizika a blokátory

Vlastník a závislost každého rizika jsou v `03_ROADMAP.md` v sekci „Technické dluhy – zařazení podle WP-03“.

1. Pi release nenasazen; Pi stav nelze považovat za ověřený.
2. Discord doručení „právě jednou“ není možné; při nedostupné historii může vzniknout duplikát.
3. Živé kontrakty GitHub/Discord/Ollama nejsou testovány.
4. `user_version` vs `schema_phase` je pokryto testy; deploy gate na Pi zůstává WP-07.
5. **Vyřešeno ve WP-09:** migrace 007 má mid-failure test se zachováním dat (`46dd2dc`).
6. **Vyřešeno ve WP-09:** hostitelské absolutní cesty odstraněny; čistý checkout prošel (`265a750`).
7. **Vyřešeno ve WP-09:** README sjednocen na interaktivní sudo (`410fe07`).
8. Mix nového schema 12 a starého kódu je považován za incident; migrace probíhá před swapem.

# 05 – Testing and Quality

## Testovací strategie

- **Unit tests:** konfigurace, redakce, priority, cooldown, queue claim, validace modelu, formátování zpráv.
- **Integration tests:** kompletní GitHub pipeline s fake API (`tests/integration/test_github_pipeline.py`, 11 testů).
- **Behavior tests deploy skriptu:** skutečný `deploy/deploy.sh` proti fake Pi/sudo/systemctl/curl/git/rsync harnessu.
- **Safety/static tests:** kontrola šablon, systemd units, env příkladů, migration chain, lockfiles.
- **Migration tests:** idempotence, transakční rollback, legacy upgrade, ochrana dat při 005→006 a 006→007.
- Žádné testy nevolají skutečný GitHub, Discord ani Pi. Externí chování je simulováno.

## Ověřené testovací základy

- Datum: 2026-12-08 (WP-09 release review).
- Příkaz: `.venv/bin/python -m pytest -q --override-ini addopts=`.
- Výsledek: **403 passed, 1 warning**; ověřeno v pracovním stromu i v čistém checkoutu finálního HEAD.
- Varování: `StarletteDeprecationWarning: Using httpx with starlette.testclient is deprecated`.
- `pyproject.toml` má `addopts = "-q"`, takže dvojí `-q` skrývá součet; pro jednoznačný výsledek používej override výše.
- Historické baseline 370/378 a dřívější chybný součet 369 nejsou aktuální; rozhodující je kolekce `403 tests collected` a výsledek z čistého checkoutu.

## Povinné validace

```bash
bash -n deploy/deploy.sh
.venv/bin/ruff check .
git diff --check
.venv/bin/python -m pytest -q --override-ini addopts=
```

Volitelně, pokud se mění integrační cesta:

```bash
.venv/bin/python -m pytest tests/integration -q --override-ini addopts=
```

## Pokrytí podle oblastí

| Oblast | Testy | Co je pokryto |
|---|---|---|
| Config | `tests/test_config.py` (49) | defaults, TOML/env precedence, loopback, GitHub credentials, Ollama URL, lease budget |
| GitHub API/auth/origins | `test_github_api.py`, `test_github_auth.py`, `test_github_origins.py` | trusted origins, redirect rejection, JWT, rate limit, read-only methods, redaction |
| Webhook/queue/worker | `test_github_webhook.py`, `test_github_queue.py`, `test_github_worker.py`, integration | HMAC, body limits, dedupe, atomic claims, retries, heartbeat, shutdown, crash recovery |
| AI analysis | `test_analysis.py` (8) | bounds, sanitization, prompt injection resistance, strict output, Ollama client, persistence, responsiveness |
| Notifications | `test_notifications.py` (23) | dedupe, cooldown, P1/P2/P3 escalation, retry, dead letter, ACK, claims, migration preservation, retention protection |
| Discord | `test_discord_bot.py` (32), `test_github_notification_integration.py` (8) | message ID, retry, ACK allowlist, cursor, reconciliation, history failures, token redaction, API failure notification, HTTP request construction |
| Deployment | `test_deployment_preparation.py`, `test_deployment_safety_m823.py` (9), `test_deployment_behavior_m824.py` (8), failure simulations | confirmation gates, backup, migration validation, rollback, Discord policy, real script behavior with fake harness |
| Database | `test_database.py`, migration tests | version 7, indexes, migration transaction rollback, legacy upgrade, 005–007 preservation |

## Známé mezery

1. Žádné live kontraktní testy GitHub, Discord ani Ollama; vše je fake.
2. ~~`HttpDiscordGateway` internals nejsou přímo testovány.~~ **Vyřešeno ve WP-09** (`46dd2dc`): Authorization header, request construction a rate-limit cesta jsou pokryté offline testy.
3. ~~Migrace 007 nemá test selhání uprostřed DROP/rename.~~ **Vyřešeno ve WP-09** (`46dd2dc`): test seeduje data, selže během 007 a ověří jejich přežití.
4. ~~Nesoulad `user_version` a `app_meta.schema_phase` není testován.~~ **Vyřešeno**: concurrency/full-chain testy pokrývají re-check a soulad.
5. ~~Hostitelské absolutní cesty nejsou přenositelné.~~ **Vyřešeno ve WP-09** (`265a750`): čistý checkout prošel.
6. Výkonnostní údaje v README nejsou automatizovaně ověřeny.
7. Migrator edge cases (gaps, duplicate numbering, no-op files) nejsou testovány.
8. Cross-platform tvrzení v README není ověřeno; deploy testy předpokládají POSIX.
9. Automatická rotace technických logů na 30 dní není implementována ani otestována; je to schválená politika mimo DB retention runner.

## Retence a bezpečné mazání

- **Stav:** schváleno 2026-11-30; DB implementace dokončena a commitnuta ve WP-09 (`1553adb`, `46dd2dc`). GitHub události 180 dní, notifikace 90 dní, audit bez mazání.
- **Rozsah WP-05:** původní dluh 11 je pro DB vyřešen; nové monitory musí mít retenci od začátku a nesmí zavádět obecný cleanup framework. Technické logy zůstávají politikou mimo DB.
- **Schválená politika:**
  - **Auditní záznamy:** bez automatického mazání (např. `github_audit`, `notification_audit`).
  - **GitHub události:** 180 dní (`github_events`, související `github_jobs` a `github_incident_analyses` pro staré záznamy bez rozpracovaných `queued`/`running` jobů). Audit není mazán.
  - **Notifikace:** 90 dní (`notification_events`, `notification_deliveries`) s ochranou rozpracovaných (`queued`/`processing`).
  - **Technické logy:** 30 dní (souborové/aplikační logy; rotace mimo DB). Jde o schválenou politiku, ale automatizovaná rotace není součástí retention runneru a v tomto rozsahu nebyla implementována.
  - **Rozpracované úlohy:** bez automatického mazání (`github_jobs` ve stavu `queued`/`running`, `notification_deliveries` ve stavu `queued`/`processing`).
- **Implementace:** `retention_cleanup_github_events` (GitHub repository) a `retention_cleanup_notifications` (notifications repository) – doménově specifické, transakční, s ochranou rozpracovaných záznamů. Technické logy nejsou součástí DB.
- **Automatické spouštění (WP-07A-3):** `src/jarvis/maintenance/retention.py` – disabled-by-default runner, testy `tests/test_retention_maintenance.py` (default off, obě části, izolace selhání, ochrana pending/in-progress/audit, idempotence, neaktivace timeru). Timer není nainstalovaný/aktivovaný.
- **Bezpečnostní pravidla:** mazání je omezené časem, nesmí odstranit auditní ani rozpracované/procesní záznamy; operace je testována a musí být auditovatelná.

## Pi rehearsal

- Rehearšál je **operator-only**; asistent nesmí provádět SSH ani Pi operace bez explicitního schválení.
- Lokální WP-08 deployment rehearsal (fake Pi harness) prošel **50/50 kontrol**; důkaz `/tmp/opencode/wp08/results-20261207T210659Z.json`. Nejde o reálný Pi deploy.
- Postup: nejdřív read-only kontroly, pak mutující kroky jen po schválení.
- Skript vyžaduje `PI_HOST`, `JARVIS_DEPLOY_CONFIRM=DEPLOY`, `JARVIS_DISCORD_START=true|false`, interaktivní sudo, čistý checkout a ne `master`/`main`.
- Po deployi ověřit: `/health`, `/status`, `/github/admin/status`, schema `7`, `PRAGMA integrity_check=ok`, systemctl stav obou služeb, logy bez tokenů.
- Při selhání zachovat výstup, identifikovat backup timestamp a postupovat rollbackem; žádné automatické opravy asistentem.

## Definice dokončení

Úkol je dokončený, když:

- prošly všechny čtyři povinné validace;
- žádné nové skutečné secrets ani lokální konfigurace;
- `git diff --check` čistý;
- změna má test nebo je zdokumentované, proč test není možný;
- `PROJECT_STATUS.md` a `03_ROADMAP.md` jsou aktualizovány;
- pro Pi/externí akce existuje explicitní schválení, nebo se neprovedly.

## Pracovní balíček WP-05 – Testing and quality

- **Stav:** dokončeno v WP-09 (2026-12-08).
- **Úkoly:** vyřešit výše uvedené mezery v pořadí podle rizika; začít přenositelností testů a migrací 007; přidat HTTP request construction test pro Discord gateway.
- **Závislosti:** `WP-04`.
- **Požadované změny:** testy a tato dokumentace; minimální kódové změny jen při odhalené chybě.
- **Testy:** plná validace **403 passed, 1 warning** v pracovním stromu i čistém checkoutu; žádné live externí volání. WP-09 commity `46dd2dc` a `1553adb`.
- **Kritéria dokončení:** splněno pro původní mezery 2–5; live kontrakty, výkon, migrator edge cases a technická log rotace jsou evidované jako rizika.
- **Blokátory:** live kontrakty a Pi prostředí nejsou dostupné.
- **Požadované schválení:** žádné pro lokální testy; externí kontrakty a Pi vyžadují schválení.

# PROJECT STATUS

Poslední ověření: 2026-12-08.

## Základní stav

| Položka | Stav |
|---|---|
| Branch | `feature/m7-incident-analysis` |
| Poslední validovaný commit | `9f4c9fe` (`docs(status): record WP-09 release-candidate verification`); tento následný status refresh je pouze dokumentační |
| Předchozí základ před WP-09 | `e7b1037` (`feat(retention): add disabled-by-default maintenance runner`) |
| WP-09 commity | `1553adb`, `883fa09`, `7f67ea4`, `265a750`, `46dd2dc`, `410fe07`, `5e0b01d`, `9f4c9fe`; tento následný status refresh je dokumentační |
| Push/merge | Žádný; vše je pouze lokálně commitnuté |
| Pracovní strom | Po tomto status refreshi čistý |
| Schema | 7 (`user_version=7`, `app_meta.schema_phase='7'`), bez nové migrace |
| Lokální testy (pracovní strom) | `bash -n deploy/deploy.sh` OK; `.venv/bin/ruff check .` OK; `git diff --check` OK; `pytest --override-ini addopts=` → **403 passed, 1 warning**, 133.63s, exit **0** |
| Čistý checkout (git archive `9f4c9fe`) | Import `jarvis`, `jarvis.main` a retention runneru OK z čistého `src`; collect **403 tests**; plná sada **403 passed, 1 warning**, 131.93s, exit **0** |
| Retenční import | `jarvis.maintenance.retention` import OK, hodnoty `180` a `90` |
| Raspberry Pi | Tento release nenasazen; žádné SSH/Pi/deploy v tomto úkolu. Lokální WP-08 deployment rehearsal **50/50 PASS** |
| Externí API | Žádné živé GitHub/Discord/Ollama volání |
| Skutečné secrets | Žádné reálné credentials v kontrolovaném diffu ani untracked dokumentaci; backup zůstává citlivý a mimo repo |
| Runtime architektura | Bez nových služeb a migrací; retention timer a Discord zůstávají vypnuté/neinstalované |

## Release decision

- **Lokální release candidate: READY** – kód, testy, playbook a čistý checkout jsou konzistentní; kritický import blocker je opraven.
- **Pi produkce: NOT READY** – chybí skutečný Pi rehearsál/deploy, ARM64/Python 3.13 wheel ověření, reálné env soubory, živé kontrakty a rozhodnutí o aktivaci retenčního timeru.
- Doporučení: použít tento stav jako release candidate pro schválený Pi rehearsál, nikoli jako důkaz produkčního provozu.

## Co je hotové v kódu

- GitHub webhook ingestion, HMAC, body limits, trusted origins, GitHub App auth, read-only API client.
- Durable GitHub queue s lease/claim/retry/heartbeat/dead-letter a admin endpointy.
- Lokální Ollama incident analýza s prompt-injection obranou a strict JSON validací.
- Notification outbox, P1/P2/P3, dedupe, cooldown, eskalace, retry a ACK.
- Samostatný Discord text bot s allowlistovaným ACK, cursor/claim a reconciliation.
- Migrace 001–007 a deploy šablony/systemd units s testy rollbacku a safety.
- M8.2.5 reliability opravy v kódu a testech.
- Doménová DB retence: GitHub events 180 dní, notifikace 90 dní, audit bez mazání, ochrana rozpracovaných.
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

## WP-11A – Deployment/rollback hardening (tento worktree, sandbox-only ověření)

- Worktree: `/home/chlup/jarvis-wp11a`, branch `wp/11a-deployment-recovery` (base `3790514`). Nedotčeno `/home/chlup/jarvis`, žádný SSH/Pi/produkční deploy/rollback/push/merge.
- Commity v tomto úsilí (relevantní): `61bf2ae fix(deploy): harden deploy/rollback flow with rollback_remote helper` (+ následné dokumentační úpravy v tomto kroku, zatím necommitnuté pokud nebyly přidány – viz git status). Změny: `deploy/deploy.sh`, nový `deploy/rollback_remote.sh`, úpravy deployment/retention testů dle nové logiky (sandbox harness).
- Ověřeno lokálně v worktree: `bash -n` pro oba skripty OK, Ruff OK na dotčené testy i `ruff check .` (celý repozitář) OK, `git diff --check` OK, deployment + failure + preparation + behavior sady OK, `tests/test_retention_maintenance.py` OK, **plná `pytest -q` = 414 passed, 1 warning** (viz níže po dokončení dokumentace/commitu). **Rollback byl ověřen pouze v izolovaných testovacích sandboxech**, ne na Raspberry Pi.
- **Zbývá:** aktivace retence na Pi (instalace/`systemctl enable --now jarvis-maintenance.timer` a `JARVIS_RETENTION_ENABLED=true`) vyžaduje samostatné schválení. Doporučení je ponechat timer vypnutý i po prvním rehearsalu.

## Retenční politika

- **Audit:** `github_audit` a `notification_audit` se automaticky nemažou.
- **GitHub:** `github_events` 180 dní; související joby/analýzy se nemažou, pokud jsou `queued`/`running`.
- **Notifikace:** 90 dní; `queued`/`processing` deliveries se chrání.
- **Technické logy:** schválená politika 30 dní; rotace je mimo DB a **není automatizovaná** retention runnerem. To zůstává otevřené provozní riziko.
- **Aktivace:** timer i `JARVIS_RETENTION_ENABLED` jsou vypnuté; žádné automatické mazání neběží.

## Co není hotové

- Web monitoring, server/network monitoring.
- TTS/Piper, hlasový výstup/vstup, obousměrná hlasová komunikace.
- Telefonní hovory.
- Akcie, trhy, zprávy.
- Automatické opravy produkce a automatické obchodování; záměrně mimo rozsah.
- Skutečný Pi deploy a Pi rehearsál.
- Živé kontraktní testy GitHub/Discord/Ollama.
- Automatická 30denní rotace technických logů.
- Obecný monitorovací framework, plugin registry ani polymorfní event tabulka; záměrně neexistují.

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
8. Mix nového schema 7 a starého kódu je považován za incident; migrace probíhá před swapem.
9. `claim_due_deliveries()` nefiltruje adapter; před druhým delivery kanálem je nutná oprava.
10. Cooldown nefiltruje stav doručení; `dead` pokus může potlačit novou notifikaci.
11. **DB retence vyřešena:** GitHub 180 dní, notifikace 90 dní, audit bez mazání. **Technické logy 30 dní jsou politika, ale automatická rotace není implementována.**
12. Deploy nekontroluje deklarovaný mode `0640` env/config.
13. **Vyřešeno ve WP-09:** `Settings` validuje při konstrukci i `replace()` (`883fa09`).
14. **Vyřešeno ve WP-09:** lifespan uklízí worker při selhání startu (`7f67ea4`).
15. Webhook může být přijat i při vypnutém workeru; accepted jobs pak nemají konzumenta.
16. AI cache je klíčována pouze `delivery_id`, nikoli hashem kontextu.
17. Deploy skript a testy tvrdě očekávají verzi 7 a migrace 001–007; migrace 008 vyžaduje aktualizaci.
18. **Vyřešeno v WP-07A-2:** souběžný start nezdvojí migraci ani nenechá DB na neúplné verzi.
19. **WP-07A-3 runner je implementován, ale neaktivní:** timer ani `JARVIS_RETENTION_ENABLED=true` nejsou aktivní; skutečné mazání vyžaduje explicitní schválení a instalaci.
20. ARM64/Python 3.13 wheel dostupnost pro cílový Pi nebyla ověřena v tomto prostředí.

## Schválení potřebná před dalším postupem

- `git push`, merge nebo jakákoli změna vzdáleného repozitáře: výslovné schválení.
- SSH, Pi, deploy, migrace na Pi, restart služeb, rollback: výslovné schválení.
- Změna produkční konfigurace nebo secrets: výslovné schválení.
- Reálné externí akce nad rámec read-only odběru a textových notifikací: výslovné schválení.
- Aktivace retention timeru nebo Discord bota: výslovné schválení.
- Automatické opravy, obchodování, telefonie: záměrně zakázáno bez nového návrhu a schválení.

## Doporučený další krok

1. Explicitně schválit Pi rehearsál a připravit reálné env soubory mimo repo.
2. Na Pi ověřit Debian 13/aarch64/Python 3.13 a dostupnost wheelů.
3. Provést read-only preflight, zálohu a rehearsál; teprve potom rozhodnout o produkčním deployi.
4. Ponechat retention timer i Discord start vypnuté, dokud neproběhne samostatné schválení.

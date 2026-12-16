# 03 – Roadmap

## Výchozí bod

- Datum ověření: 2026-12-16.
- Branch: `wp/15-ai-extension-integration` v worktree `/home/chlup/jarvis-wp15` (base `5505c3278e930da38bd5ba235086086a8d8916d1` = notification fix + WP-14).
- Commit: `5505c3278e930da38bd5ba235086086a8d8916d1` (includes notification fix schema 11, WP-12 web monitoring, WP-14 infra monitoring schema 12) + WP-15 AI extension changes (uncommitted).
- Schema: 13 (`user_version=13`, `app_meta.schema_phase='13'` v worktree). Remote `main` remains at `f209abd` (schema 7).
- Lokální testy: pending full validation.
- Pi: release nenasazen, žádné SSH volání nebylo provedeno.
- Playbook: soubory `00`–`09`, `ADR.md` a `PROJECT_STATUS.md` aktualizovány pro WP-15 integraci.

## Cílový systém

Lokální monitorovací asistent na Pi 5, který postupně přidá GitHub, web, servery/síť, AI analýzu, notifikace, hlas a volitelně telefonii a tržní data. Každá nová doména musí respektovat existující bezpečnostní hranice: lokální provoz, secrets mimo repozitář, lidské schválení externích akcí, žádné automatické opravy ani obchodování.

## Fáze a balíčky

Balíčky `WP-01`–`WP-09` odpovídají dokumentům `01`–`09`. Uživatel je může spouštět jednotlivě nebo v rozsazích. Rozsah znamená postupné dokončení úkolů, ne čtení.

## Pravidla rozsahu a zastavení

- `WP-xx` odpovídá souboru `xx_*.md`; hranice balíčku je dána jeho „Požadované změny“.
- Rozsah `1–3` znamená postupně `WP-01` → `WP-02` → `WP-03` a zastavení na hranici `WP-04`, dokud uživatel nezadá další práci.
- Po každém balíčku se aktualizují `03_ROADMAP.md` a `PROJECT_STATUS.md`; ostatní soubory se mění jen tehdy, když to daný balíček výslovně vyžaduje.
- WP-03 zasahuje pouze do `03_ROADMAP.md` a `PROJECT_STATUS.md`. Technické dluhy z `PROJECT_STATUS.md` se v něm klasifikují podle závislostí, ne opravují automaticky.
- Okamžitě se zastaví při chybějícím schválení, Pi/SSH zásahu, produkční konfiguraci, reálných secrets, externí akci, automatické opravě nebo nejasném blokátoru.
- Testy ve WP-03 jsou regresní kontrolou nezměněného kódu; WP-03 sám žádné runtime změny neprovádí.

## Vstupy a závislosti WP-03

- `WP-01` dokončen: vyřešen drift o AI/monitoringu a určena priorita domén.
- `WP-02` dokončen: architektura odpovídá kódu, vznikl `ADR.md` a rozdělení skutečných nedostatků versus budoucích požadavků.
- Další vstupy: aktuální Git stav, `PROJECT_STATUS.md`, aktuální testovací baseline **403 passed** a seznam rizik v `PROJECT_STATUS.md`.

### WP-01 – Vize a rozsah

- **Stav:** dokončeno 2026-11-29.
- **Úkoly:** odstranit rozpory v dokumentaci o AI/monitoringu; udržet capability matrix; rozhodnout prioritu budoucích domén.
- **Závislosti:** žádné.
- **Požadované změny:** `README.md`, `deploy/README.md`, `docs/DEPLOYMENT_REHEARSAL_M6_1_11.md`, `00_INDEX.md`, `01_VISION_AND_SCOPE.md`, `07_DEPLOYMENT_AND_ROLLBACK.md`, `03_ROADMAP.md`, `PROJECT_STATUS.md`.
- **Testy:** historicky focusované deploy/dokumentační testy 38 passed; plná validace tehdy 370 passed, 1 warning; `bash -n`, `ruff`, `git diff --check` prošly. Aktuální baseline je 403 passed.
- **Kritéria dokončení:** splněno – žádné tvrzení, že AI není implementováno; jasné rozlišení hotovo/plánováno; validace prošla.
- **Blokátory:** vyřešeny – starý drift opraven, priorita budoucích domén zapsána do `01_VISION_AND_SCOPE.md` a do backlogu níže.
- **Schválení:** nebylo třeba; žádné funkční ani produkční změny nebyly provedeny.

### WP-02 – Architektura

- **Stav:** dokončeno 2026-11-29; žádná runtime změna.
- **Úkoly:** kompletní analýza core, API, DB/migrací, GitHub toku, AI, notifikací, Discordu, konfigurace a Pi; oddělení skutečných nedostatků od budoucích požadavků; návrh rozšíření bez zbytečných abstrakcí.
- **Závislosti:** `WP-01`; WP-02 historicky vycházel z commitu `f37e5f8`.
- **Požadované změny:** `02_ARCHITECTURE.md`, `ADR.md`, faktické korekce `07_DEPLOYMENT_AND_ROLLBACK.md`, `08_COMMUNICATION_AND_VOICE.md` a `09_OPERATIONS_AND_TROUBLESHOOTING.md`, aktualizace `00_INDEX.md`, `03_ROADMAP.md`, `PROJECT_STATUS.md`.
- **Testy:** existující lifecycle/handler/notification/Discord/DB testy + plná validace; výsledky v `PROJECT_STATUS.md`.
- **Kritéria dokončení:** splněno – architektura odpovídá kódu; hotové/plánované/navržené je odděleno; žádné neexistující funkce popsané jako hotové.
- **Blokátory:** implementace monitorů a hlasu vyžaduje samostatné schválené balíčky; v WP-02 nebyly spuštěny.
- **Schválení:** nebylo třeba; žádné produkční, externí ani Git operace nebyly provedeny.

### WP-03 – Roadmapa a stav

- **Stav:** dokončeno 2026-11-29.
- **Úkoly:** aktualizovat tuto roadmapu a `PROJECT_STATUS.md`; udržet seznam závislostí, rizik a blokátorů; rozplánovat budoucí balíčky a technické dluhy podle skutečných závislostí.
- **Závislosti:** `WP-01`, `WP-02` – oba dokončeny; bez nich by nebyl pravdivý capability matrix ani architektonické rozdělení dluhů.
- **Požadované změny:** `03_ROADMAP.md`, `PROJECT_STATUS.md`. Žádné jiné soubory nebyly v tomto balíčku upraveny.
- **Testy:** kontrola konzistence dokumentů; relevantní regresní sada `tests/test_app_docs.py tests/test_deployment_preparation.py`; plná validace tehdy 370 passed, 1 warning. Aktuální baseline je 403 passed.
- **Kritéria dokončení:** splněno – pravidla rozsahu a zastavení jsou explicitní; stav v `PROJECT_STATUS.md` odpovídá Gitu, testům a dokumentaci; technické dluhy mají přiřazeného vlastníka v roadmapě.
- **Blokátory:** žádné v rozsahu WP-03. Položky vyžadující Pi, externí akce nebo změnu kódu zůstávají v navazujících balíčcích a nebyly zahájeny.
- **Schválení:** nebylo třeba; žádné produkční, externí ani Git operace nebyly provedeny.

### WP-04 – Development workflow

- **Stav:** dokončeno 2026-11-29.
- **Úkoly:** odstranit hostitelské absolutní cesty z testů; sjednotit lokální příkazy na `.venv/bin`; posílit validaci `Settings` a cleanup lifespanu; doplnit konkrétní checklist pro migraci 008; posílit pravidla Git a OpenCode.
- **Závislosti:** `WP-01`–`WP-03`; všechny dokončeny před zahájením.
- **Požadované změny:** `src/jarvis/core/config.py`, `src/jarvis/core/lifecycle.py`, `tests/test_api.py`, `tests/test_legacy_app_startup.py`, `tests/test_migration_legacy_upgrade.py`, `tests/test_deployment_failure_simulation2.py`, `04_DEVELOPMENT.md`, `03_ROADMAP.md`, `PROJECT_STATUS.md`.
- **Testy:** relevantní sada tehdy 68 passed; plná validace tehdy 370 passed, 1 warning. Změny byly commitnuty ve WP-09: `883fa09` (Settings), `7f67ea4` (lifespan), `265a750` (přenositelnost testů); aktuální baseline 403 passed a čistý checkout prošel.
- **Kritéria dokončení:** splněno – žádné hostitelské cesty v commitovaných testech; příkazy používají `.venv/bin`; `Settings` a `replace()` prochází stejnou validací; lifespan uklízí worker při selhání; checklist migrace 008 je konkrétní.
- **Blokátory:** žádné. Legacy DB fixture byla nahrazena syntetickou DB v `tmp_path`.
- **Schválení:** žádné pro lokální testy, dokumentaci ani změny validace/cleanupu.

### WP-05 – Testing and quality

- **Stav:** dokončeno v WP-09 (2026-12-08).
- **Úkoly:** pokrýt specifické mezery – HTTP request construction pro Discord gateway, multi-row a mid-rebuild scénář migrace 007, nesoulad `user_version`/`schema_phase`, výkonostní baseline.
- **Závislosti:** `WP-04`.
- **Retence:** schválena a implementována pro DB kategorie – GitHub events 180 dní, notifikace 90 dní, audit bez mazání, ochrana queued/running a queued/processing. Technické logy 30 dní jsou politika mimo DB; automatizovaná rotace není implementovaná.
- **Požadované změny:** nové testy v `tests/`, aktualizace `05_TESTING_AND_QUALITY.md`, `03_ROADMAP.md` a `PROJECT_STATUS.md`.
- **Testy:** `pytest`, `ruff`, `bash -n`, `git diff --check`; WP-09 doplnil Discord HTTP testy (`46dd2dc`), mid-failure migrace 007 (`46dd2dc`) a retenční GitHub cleanup (`1553adb`).
- **Kritéria dokončení:** splněno pro původní gapy; každý identifikovaný gap je pokryt testem nebo explicitně přijat jako riziko (live kontrakty, výkon, technická log rotace).
- **Blokátory:** žádné live API kontrakty; testy zůstávají offline.
- **Schválení:** žádné pro lokální testy; live kontrakty vyžadují samostatné schválení.

### WP-06 – Security and safety

- **Stav:** dokončeno (2026-12-06).
- **Úkoly:** threat model, secrets scan, redaction, loopback, trusted origins, systemd hardening, human approval hranice; regresní testy/kód pouze při reálném nálezu (žádný nenalezen).
- **Závislosti:** `WP-01`, `WP-02`, `WP-05`.
- **Požadované změny:** `06_SECURITY_AND_SAFETY.md` (provedené kontroly, přesné výsledky validací). Žádné změny runtime kódu/testů/schema.
- **Testy (2026-12-06, root `/home/chlup/jarvis`):** `bash -n deploy/deploy.sh` OK; `.venv/bin/ruff check .` OK; `git diff --check` OK; `.venv/bin/python -m pytest -q --override-ini addopts=` → **378 passed, 1 warning** (`StarletteDeprecationWarning` z `fastapi.testclient`), **132.22s**, exit code **0**.
- **Kritéria dokončení:** splněno (žádné skutečné secrets v kontrolovaných souborech; kontroly a rizika zdokumentovány).
- **Blokátory/rezidua:** live kontrakty GitHub/Discord/Ollama netestovány; Discord duplicate risk; Pi nenasazen.
- **Schválení:** bezpečnostní změny kódu/politiky i externí akce vyžadují výslovné schválení (nepoužito).

### WP-07 – Deployment a Pi rehearšál

- **Stav:** lokální WP-08 deployment rehearsal dokončen (50/50 PASS); skutečný Pi deploy nezačat.
- **Úkoly:** operator-run rehearšál podle `docs/DEPLOYMENT_REHEARSAL_M6_1_11.md` a `deploy/README.md`; ověřit Debian 13, arm64, Python 3.13, env soubory, práva, zálohu, migraci na 7, health, Discord politiku a rollback.
- **Závislosti:** `WP-06`; explicitní schválení uživatele pro Pi.
- **Požadované změny:** `07_DEPLOYMENT_AND_ROLLBACK.md`, `PROJECT_STATUS.md`; WP-09 opravil README sudo, health popis a runbook SQL.
- **Testy:** deploy behavior/safety testy + lokální rehearsal harness 50/50; Pi checklist dosud neproběhl.
- **Kritéria dokončení:** Pi stav zaznamenán s datem; backup a rollback ověřeny; health/status prošly. Lokální rehearsal splněn, Pi část otevřená.
- **Blokátory:** release zatím nenasazen; asistent nesmí SSH bez schválení; sudo je interaktivní; ARM64/Python 3.13 wheel dostupnost musí být ověřena na Pi.
- **Schválení:** **povinné** před jakýmkoli Pi/SSH/deploy krokem.

### WP-08 – Communication and voice

- **Poznámka k názvu:** toto je playbook `WP-08` = Communication and Voice. Uživatelský „WP-08 deployment rehearsal“ je samostatný deployment/release zápis v `PROJECT_STATUS.md` a `07_DEPLOYMENT_AND_ROLLBACK.md`.
- **Úkoly:** udržovat notifikační politiku; navrhnout TTS/Piper a obousměrnou hlasovou komunikaci; oddělit návrh od implementace; telefonii ponechat volitelnou.
- **Závislosti:** `WP-02`, `WP-06`; pro implementaci hlasu/telefonie `WP-07`.
- **Požadované změny:** `08_COMMUNICATION_AND_VOICE.md`; budoucí moduly jen po samostatném balíčku.
- **Testy:** existující notification/Discord testy; pro voice budou nutné lokální audio fixture tests.
- **Kritéria dokončení:** hotové textové notifikace zůstávají funkční; voice/phone nejsou označeny jako hotové bez kódu.
- **Blokátory:** neexistuje TTS dependency, audio stack ani telefonní provider.
- **Schválení:** externí hlasové/telefonní služby vyžadují výslovné schválení.

### WP-09 – Operations a troubleshooting

- **Stav:** dokončeno v rámci WP-09 release review (2026-12-08); runbooky opraveny, reálná Pi zkušenost chybí.
- **Úkoly:** doplnit provozní runbooky, monitoring, incident postupy, údržbu, rotaci secrets a diagnostiku; zajistit, aby runbooky rozlišovaly lokální a Pi kroky.
- **Závislosti:** `WP-07`, `WP-08` pro communication část.
- **Požadované změny:** `09_OPERATIONS_AND_TROUBLESHOOTING.md`, `PROJECT_STATUS.md`.
- **Testy:** tabletop průchod runbooky; opraveny SQL stavy `running` a `state`, nahrazena chybějící `sqlite3` CLI alternativa; žádné produkční akce bez schválení.
- **Kritéria dokončení:** operátor může postupovat samostatně; každý produkční krok má schválení; SQL a health popis odpovídají kódu.
- **Blokátory:** chybí reálná zkušenost z Pi provozu; `sqlite3` CLI na Pi není.
- **Schválení:** jakákoli produkční akce vyžaduje výslovné schválení.

### WP-07A – Security & Data Integrity Remediation (audit P1)

- **Úkoly:** opravit P1 nálezy bezpečnostního auditu: (1) retence notifikací nesmí mazat rozpracované, (2) souběžná inicializace DB nesmí zdvojit migrace.
- **Závislosti:** `WP-05` (retence), `WP-06` (audit); bez Pi/SSH/deploy.
- **Stav:**
  - `7A-1` hotovo (commit `b711bac`) – `retention_cleanup_notifications()` chrání `QUEUED`/`PROCESSING`, atomické mazání v `BEGIN IMMEDIATE`, audit se nemaže; testy v `tests/test_notifications.py`.
  - `7A-2` hotovo (commit `8e71821`) – `migrator.migrate()` serializuje pending migrace přes `BEGIN IMMEDIATE` + re-check `PRAGMA user_version`, `Database.initialize()` zvládá WAL přechod při souběhu; testy v `tests/test_migration_concurrency.py`.
  - `7A-3` hotovo (commit `e7b1037`) – samostatný `python -m jarvis.maintenance.retention` znovupoužívá existující cleanup funkce; **defaultně vypnuto** přes `JARVIS_RETENTION_ENABLED=false`, ochrana je v runneru (chybějící/neplatná hodnota = žádné mazání). systemd `jarvis-maintenance.service`/`.timer` jsou připravené šablony, **neinstalované a neaktivované**; deploy je neinstaluje. Testy v `tests/test_retention_maintenance.py`. **WP-09 doplnil chybějící `retention_cleanup_github_events()` do `github/repository.py` (commit `1553adb`)**; před tím byl runner v HEAD nefunkční při importu.
  - `7A-3` **aktivace** (instalace timeru + `enable --now` na Pi) zůstává **nezačato** a vyžaduje samostatné schválení.
- **Požadované změny:** `src/jarvis/notifications/repository.py`, `src/jarvis/database/migrator.py`, `src/jarvis/database/database.py`, `src/jarvis/maintenance/retention.py`, `deploy/jarvis-maintenance.service`, `deploy/jarvis-maintenance.timer`, `deploy/jarvis.env.example`, testy.
- **Testy:** existující migrační/notifikační sady + nové deterministické concurrency testy + 14 testů retention runneru (default off, obě části, selhání jedné části, ochrana pending/in-progress/audit, idempotence, neaktivace timeru).
- **Blokátory:** žádné pro 7A-1/7A-2/7A-3 implementaci; aktivace retence na Pi (instalace + enable timeru) vyžaduje schválení provozního režimu.
- **Schválení:** změna retenční politiky / aktivace retence na Pi vyžaduje výslovné schválení.

## Budoucí backlog mimo dokumenty 01–09

Tyto položky zatím nejsou balíčky; pořadí vychází z rozhodnutí WP-01 v `01_VISION_AND_SCOPE.md`. Závislosti a hranice určuje WP-02 v `02_ARCHITECTURE.md` a `ADR.md`:

1. Web monitoring – URL probing, change detection, integrace do notifikačního outboxu. Závislost: validace config, migrace 008, aktualizace deploy kontroly 001–007.
2. Server/network monitoring – active probes, latency, port checks, lokální health agregace. Závislost: SSRF-safe validace cílů a vlastní tabulky.
3. AI rozšíření – více modelů, lepší summarizace, korelace napříč zdroji, stále lokálně. Závislost: analýzy vázané na konkrétní doménu, ne polymorfní tabulka.
4. Voice – Piper/TTS, hlasový vstup, obousměrný režim. Závislost: adapter filter v notifikacích, audio security review, nový systemd unit.
5. Markets – akcie, trhy, zprávy; pouze read-only data, žádné obchodování. Závislost: samostatný read-only provider a schválení externího zdroje.
6. Telefonie – volitelné, pouze s explicitním providerem a schválením.

## Technické dluhy – zařazení podle WP-03

Rozhodnutí WP-03: žádný z níže uvedených dluhů se nepřesouvá do WP-03 ani se v něm neopravuje. WP-03 pouze určuje vlastníka a závislost, aby „Pokračuj balíčkem N“ mělo jednoznačný význam.

| Riziko ze `PROJECT_STATUS.md` | Vlastník | Rozhodnutí a závislost |
|---|---|---|
| 1. Pi release nenasazen | WP-07 | Bez explicitního schválení nelze ověřit; WP-03 pouze eviduje |
| 2. Discord „právě jednou“ nelze zaručit | WP-08 | Současné chování je přijaté riziko; řešit s claim/reconciliation, ne v WP-03 |
| 3. Živé GitHub/Discord/Ollama kontrakty | WP-06, WP-07, WP-08 | Externí akce vyžadují schválení; offline testy zůstávají hranicí |
| 4. `user_version` vs `schema_phase` | WP-05 + WP-07 | Test přidán (WP-07A-2 concurrency + full-chain); deploy gate zůstává WP-07 |
| 5. Migrace 007 bez mid-failure testu | WP-05 | **Vyřešeno ve WP-09** testem se seedovanými daty a ověřením přežití po selhání (`46dd2dc`) |
| 6. Absolutní cesty v testech | WP-04 | **Vyřešeno ve WP-09**: cesty odstraněny, čistý checkout prošel (`265a750`) |
| 7. `README.md:119` neinteraktivní sudo | WP-07 | **Vyřešeno ve WP-09** (`410fe07`); Pi deploy stále neproveden |
| 8. Mix schema 7 a starého kódu | WP-07 | Incidentní scénář závisí na pořadí migrace/swapu |
| 9. `claim_due_deliveries()` nefiltruje adapter | WP-08 | Blokátor druhého delivery kanálu; nutný před hlasem |
| 10. Cooldown ignoruje `dead` doručení | WP-08 | Notifikační politika, ne roadmapa |
| 11. Retence DB dat a technických logů | WP-05 + WP-07 | **DB retence vyřešena**: GitHub 180 dní, notifikace 90 dní, audit bez mazání, runner defaultně vypnutý. Technické logy 30 dní jsou politika mimo DB; automatická rotace není implementována. |
| 19. Retenční timer není aktivní | WP-07 | Vědomé omezení; instalace/`enable --now` vyžaduje samostatné schválení |
| 12. Deploy neověřuje mode `0640` | WP-07 | Pi/oprávnění; bez SSH nelze ověřit |
| 13. `Settings` může obejít GitHub validaci | WP-04 + WP-06 | **Vyřešeno a commitnuto ve WP-09** (`883fa09`): `Settings` validuje při konstrukci i `replace()` |
| 14. Lifespan cleanup před `try/finally` | WP-04 | **Vyřešeno a commitnuto ve WP-09** (`7f67ea4`): worker se uklidí při selhání startu |
| 15. Webhook přijat při vypnutém workeru | WP-04 + WP-09 | Konzistence runtime a provozní diagnostika |
| 16. AI cache bez `context_sha256` | Budoucí AI balíček za WP-08 | Rozšíření AI analýzy; WP-03 ho nezařazuje do monitorů |
| 17. Deploy/testy tvrdě očekují 001–007 | WP-07, vázáno na WP-04 | Aktualizace přijde s migrací 008, ne dříve |
| 18. Souběžná inicializace DB / dvojitá migrace | WP-07A-2 (hotovo) | Serializováno v migrátoru (`BEGIN IMMEDIATE` + re-check) a WAL retry; bez závislosti na systemd |

## Pravidla aktualizace

- Po každém balíčku se změní stav v `PROJECT_STATUS.md`.
- Pokud se změní rozsah, závislost nebo blokátor, aktualizuje se `03_ROADMAP.md`.
- Pokud se změní architektura, aktualizuje se `02_ARCHITECTURE.md`.
- Pokud se přidá migrace, aktualizuje se `02_ARCHITECTURE.md`, `04_DEVELOPMENT.md`, `05_TESTING_AND_QUALITY.md`, `07_DEPLOYMENT_AND_ROLLBACK.md` a `PROJECT_STATUS.md`.
- Pokud se v `PROJECT_STATUS.md` objeví nové riziko, zařadí se do tabulky výše podle závislosti; bez tohoto zařazení se nepředpokládá oprava v aktuálním balíčku.
- Agent se zastaví na hranici právě dokončeného balíčku a nezačne další bez výslovného zadání nebo schválení.

### WP-13 – Production stabilization (web monitoring)

- **Stav:** lokálně dokončeno v worktree `/tmp/wp14-staging` (2026-12-15), **uncommitted**, Pi neověřeno.
- **Provedeno:** docs/schema/deploy reconciliation (schema 10/11/12 chain), local gates (ruff/pytest/git diff --check/bash -n), status doc `WP-13_PRODUCTION_STABILIZATION.md`.
- **Blokátory:** no Pi SSH creds; no production verification/deploy.

### WP-14 – Server/network monitoring

- **Stav:** lokálně implementováno v `/tmp/wp14-staging` (2026-12-15), **uncommitted**, default OFF, Pi neověřeno.
- **Provedeno:** migration `012_infra_monitoring.sql` (phase 12), `infra_monitoring` package (host/TCP/DNS/ICMP/service probes, threshold evaluation, dedupe/outbox, lease-safe worker, bootstrap, retention), read-only `/infra/admin/*`, config/lifecycle/router/retention/deploy wiring, tests.
- **Kritický konflikt:** migration number **012** follows notification fix `011`; both isolated. Safe sequential plan: merge notification fix as 011 first; then WP-14 as 012 (already done here); preserve both histories; rerun full suite.
- **Blokátory:** integration order decision; Pi SSH; explicit commit/push approval.

### WP-15 – AI extension (historical context, recurring incidents, trends, recommendations)

- **Stav:** integrační větev `wp/15-ai-extension-integration` v `/home/chlup/jarvis-wp15`, změnové sady připraveny, **necommitnuté**.
- **Provedeno:** migrace `013_ai_extension.sql` (phase 13), přidány tabulky `ai_recurring_patterns`, `ai_trend_snapshots`, `ai_recommendations` a indexy na `github_incident_analyses`; rozšíření modelů, kontextu, Ollama klienta, repository, service; cílené testy v `tests/test_ai_extension.py` (migrace 013, historický kontext, doporučení, Ollama timeout/retry, idempotentnost).
- **Konflikty:** stará WP-15 migrace `008_ai_extension.sql` konfliktovala s existující `008_web_monitoring.sql` – vyřešeno přejmenováním na `013` a aktualizací chain na 001–013.
- **Blokátory:** žádné technické; čeká na plnou validaci (pytest, ruff, git diff --check, bash -n deploy skripty, migrační upgrade 12→13, zachování dat, idempotentní rerun) a schválení commit/publish.

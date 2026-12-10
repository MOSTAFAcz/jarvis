# 02 – Architecture

## Stav a rozsah

- Verified baseline po WP-09: branch `feature/m7-incident-analysis`, schema 7, lokální testy **403 passed, 1 warning**, pracovní strom čistý; přesný release-candidate commit viz `PROJECT_STATUS.md`. Raspberry Pi release nenasazen.
- Tento dokument popisuje **skutečnou architekturu kódu** a odděleně **návrh budoucích rozšíření**. Nové moduly, tabulky a služby níže nejsou implementovány.
- WP-02 je primárně dokumentační a analytický balíček; žádná runtime architektura nebyla změněna.

## Technologický a provozní základ

- Python `>=3.11`; cílový Pi runtime Python 3.13 ve venv.
- FastAPI + Uvicorn, výhradně loopback, `proxy_headers=False`, `/docs`, `/redoc` a `/openapi.json` vypnuté.
- SQLite jako jediný trvalý stav; `journal_mode=WAL`, `foreign_keys=ON`, `busy_timeout=30000`.
- `cryptography` pro GitHub App JWT; Ollama je externí lokální proces; Discord je přímé HTTPS volání bez SDK.
- Testy pytest + httpx, lint ruff. Žádné live volání GitHub/Discord/Ollama nebylo provedeno.

## Běhové procesy

| Proces | Spuštění | Současná úloha | Stav |
|---|---|---|---|
| API + GitHub worker | `python -m jarvis.main` | FastAPI, webhook, queue worker, volitelná AI analýza, zápis do notification outboxu | Implementováno; GitHub a AI výchozě vypnuto |
| Discord bot | `python -m jarvis.communication.discord.runner` | Doručování z outboxu, `!ack`/`/ack`, cursor a reconciliation | Implementováno; živé API netestováno |
| Retenční maintenance | `python -m jarvis.maintenance.retention` | Jednorázový úklid GitHub events a notifikací podle politiky | Implementováno; defaultně vypnuto, timer není nainstalovaný |

Trvalé služby jsou dvě; retenční maintenance je one-shot proces, nikoli třetí trvale běžící služba. Všechny procesy sdílejí SQLite. API proces používá `OutboxOnlyAdapter("discord")`, takže nemá Discord token. Skutečný Discord adapter a token existují pouze v Discord runneru.

Budoucí hlasový proces je **návrh**: samostatný konzument notification outboxu s lokálním TTS, vlastním systemd unitem a bez nároku na externí akce. Nesmí být popsán jako hotový.

## JARVIS CORE

Současné `src/jarvis/core/` je tenká vrstva, ne aplikační framework:

| Modul | Odpovědnost |
|---|---|
| `core/config.py` | výchozí hodnoty, TOML, `JARVIS_*` env, normalizace a validace, `get_settings()` |
| `core/lifecycle.py` | inicializace DB, vytvoření GitHub komponent, workeru, volitelného analyzátoru a notifieru, start/stop |
| `core/logging.py`, `core/redaction.py` | redakce tokenů, klíčů, JWT a citlivých textů |
| `core/resources.py` | mělký CPU/RAM/disk sampling pro `/status` |

Core má zůstat omezeno na konfiguraci, životní cyklus, logování a sdílené služby. Nemá obsahovat doménová pravidla GitHubu, monitoringu, AI skóre ani channel-specific tokeny.

Opravené nedostatky core vrstvy (WP-09 commity `883fa09`, `7f67ea4`):

- `Settings` nyní validuje při konstrukci i při `dataclasses.replace()`; přímé vytvoření již neobchází GitHub validaci.
- Lifespan uklízí worker při selhání startu a neponechává běžet napůl inicializované komponenty.

Zbývající nedostatky core vrstvy:

- TOML parser tiše ignoruje neznámé sekce/klíče, takže překlepy mohou vypadat jako platná konfigurace.
- `/status` kontroluje existenci souboru a `user_version >= 1`, nikoli kompletní schema 7, `schema_phase` ani reprezentativní dotaz.
- Webhook může být přijímán i když `github_worker_enabled=false`; accepted jobs pak nemají konzumenta a admin status může být zavádějící.

Rozhodnutí: core zůstane tenké. Nebude se zavádět service locator, plugin registry ani generický event bus.

## Modulová mapa

| Cesta | Odpovědnost | Stav |
|---|---|---|
| `src/jarvis/main.py` | `create_app()`, CLI, Uvicorn | Implementováno |
| `src/jarvis/core/*` | config, lifecycle, logging, redaction, resources | Implementováno |
| `src/jarvis/api/*` | health, status, webhook, local-only admin | Implementováno |
| `src/jarvis/database/*` | `Database`, migrator, SQL migrace 001–007 | Implementováno |
| `src/jarvis/github/*` | HMAC, body limit, App auth, read-only API, queue, worker, handler, notifikace | Implementováno |
| `src/jarvis/analysis/*` | kontext, Ollama klient, strict validace, persistence | Implementováno |
| `src/jarvis/notifications/*` | priority, dedupe, cooldown, eskalace, claim/lease, retry, ACK | Implementováno |
| `src/jarvis/communication/discord/*` | config, gateway, adapter, command poller, bot, runner | Implementováno |
| `src/jarvis/maintenance/*` | jednorázová retence DB dat, defaultně vypnutá | Implementováno; timer neinstalován |
| `src/jarvis/monitoring/*` | web/server/network probing | Plánováno, neexistuje |
| Voice/TTS/Piper | audio vstup/výstup, hlasové potvrzení | Navrženo, neexistuje |
| Market data | akcie, trhy, zprávy | Plánováno, neexistuje |

## API povrch

| Endpoint | Chování |
|---|---|
| `GET /health` | liveness, verze, žádné externí volání |
| `GET /status` | uptime, DB stav, CPU/RAM/disk; 503 při unhealthy DB |
| `POST /webhooks/github` | 404 když vypnutý; HMAC, body limit, validace, 202 accepted/duplicate |
| `GET /github/admin/status` | local-only GitHub/worker/schema stav a metriky |
| `GET /github/admin/events` | local-only stránkovaná metadata webhooků, max 100 |
| `GET /github/admin/jobs` | local-only stav fronty |
| `GET /github/admin/audit` | local-only sanitizované audit záznamy |

Admin endpointy odmítají proxy hlavičky a vyžadují lokální socket peer. `/health` a `/status` jsou dostupné pouze díky loopback vazbě.

## Současný tok GitHub incidentu

```text
GitHub webhook
  -> POST /webhooks/github: HMAC + body limit + UUID/event/JSON validace
  -> github_events + github_jobs + github_audit v jedné transakci
  -> GitHubWorker claim: BEGIN IMMEDIATE, lease, worker_id, attempt, fence
  -> GitHubJobHandler: read-only kontext, audit, baseline notification
  -> volitelná Ollama analýza ve worker threadu
  -> eskalace priority pouze při vyšší prioritě
  -> notification_events + notification_deliveries (outbox)
  -> Discord runner claim, send, retry, reconciliation
  -> volitelné !ack / /ack od allowlistovaného uživatele
  -> notification state = acknowledged + audit
```

Selhání:

- Context API chyba → audit `context_api_failed`, P2 notifikace „status is unknown“, job zůstává retryable.
- AI chyba → audit `analysis_failed`; baseline notifikace už může být v outboxu.
- Discord → retry s backoffem, `retry_after` respektován, dead letter po max attempts.
- Reconciliation failures → audit `reconcile_unavailable`; „právě jednou“ není zaručeno.

Skutečný transakční nedostatek: handler zapíše notifikace a analýzu dřív, než worker označí job jako done/dead. Při pádu mezi těmito kroky může dojít k opakovanému zpracování; dedupe riziko snižuje, ale neeliminuje.

## Jednotné rozhraní pro monitoring a incidenty

Současným sjednocujícím bodem není Python rozhraní, ale **notification outbox + audit**: jakýkoli budoucí zdroj může vytvořit notifikaci se svým `source`, `source_key`, `dedupe_key`, prioritou a textem. GitHub má konkrétní helper `src/jarvis/github/notifications.py`; budoucí web/server/network mají mít vlastní konkrétní helpery, nikoli sdílenou abstraktní třídu.

Minimální „incident contract“ pro budoucí zdroje:

| Pole | Význam |
|---|---|
| `source` | konkrétní doména, např. `web`, `server`, `network` |
| `source_key` | stabilní identifikátor cíle, např. target ID |
| `dedupe_key` | stabilní klíč pro potlačení opakování |
| `priority` | `P1`/`P2`/`P3` podle pravidel domény |
| `title`, `message` | krátký lidsky čitelný text bez secrets |
| `adapters` | aktuálně `["discord"]`, v budoucnu např. `["voice"]` |
| audit | doménoví audit v samostatné tabulce, ne obecná událost |

Pravidla:

- Žádný generický `MonitorSource` protokol, dokud neexistují alespoň dvě konkrétní implementace, které by skutečně sdílely kód.
- Žádná univerzální `events` tabulka s polymorfními cizími klíči.
- Žádné automatické opravy; monitory pouze zjišťují stav a doporučují člověku.
-Každý budoucí zdroj má svůj config, svůj repository/worker a svůj audit; sdílí pouze existující notifikační outbox.

Budoucí domény (neimplementováno):

| Doména | Konkrétní modul | Napojení |
|---|---|---|
| Web | `src/jarvis/monitoring/web/` | HTTP probe → `web_checks` → notifikace |
| Server | `src/jarvis/monitoring/server/` | TCP/HTTP/ICMP probe → `server_probe_results` → notifikace |
| Network | `src/jarvis/monitoring/network/` | latence/porty → výsledek → notifikace |

`psutil` v `/status` je pouze aktuální sampling, ne server monitoring.

## Databáze a datové modely

Aktuální tabulky:

| Tab. | Účel | Klíčové vazby/omezení |
|---|---|---|
| `app_meta` | verze a fáze schématu | `key` PK, `schema_phase` udržován ručně v SQL |
| `github_events` | přijaté webhooky | `delivery_id` PK, payload TEXT |
| `github_jobs` | durable queue | FK na `github_events`, status `queued/running/done/failed/dead`, lease sloupce |
| `github_audit` | GitHub audit | `delivery_id` bez FK, outcome bez CHECK |
| `github_incident_analyses` | výsledek AI per delivery | `delivery_id` UNIQUE FK, severity/confidence/attention CHECK |
| `notification_events` | notifikační události | `dedupe_key` UNIQUE, priority/state CHECK |
| `notification_deliveries` | doručení kanálu | FK na `notification_events`, lease/claim sloupce z migrace 007 |
| `notification_audit` | notifikační audit | ID bez FK |
| `discord_command_state` |.cursor pro Discord commands | `channel_id` PK, monotonic CAS |

Vazby:

- `github_events` → `github_jobs` (1:N), `github_events` → `github_incident_analyses` (1:1).
- GitHub → notifications je řetězcový klíč `github:<delivery_id>`, nikoli FK.
- `notification_events` → `notification_deliveries` (1:N); Discord message ID je v `notification_deliveries.message_id`.
- Audit tabulky jsou logické, bez FK.

Verzování:

- Migrace `NNN_*.sql`, jedna transakce na soubor, `PRAGMA user_version` aktualizován migrátorem.
- `app_meta.schema_phase` je ručně udržovaný mirror; runtime jej neporovnává s `user_version`.
- Down-migrace neexistují; rollback znamená obnovení zálohy a kódu/services ve stejné verzi.
- Deploy skript tvrdě očekává verzi 7 a soubor 001–007; migrace 008 bude vyžadovat aktualizaci skriptu, testů a dokumentace.

Skutečné nedostatky:

- Žádný migration ledger ani kontrola změny už aplikovaného souboru.
- Žádná detekce nesouladu `user_version` a `schema_phase`.
- Retence je implementovaná doménově: GitHub events 180 dní, notifikace 90 dní, audit se nikdy nemaže; chrání se queued/running joby a queued/processing deliveries.
- Technické logy mají schválenou politiku 30 dní, ale jejich rotace je mimo DB a není automatizovaná tímto runnerem.
- Audit rows bez FK mohou osiřet, pokud se v budoucnu zavede mazání; retence audit záměrně nemaže.

Budoucí migrace pro monitory (návrh, neimplementováno):

- `008_monitoring.sql` s `web_targets`, `web_checks`, volitelně `web_changes`, `server_targets`, `server_probe_results` a případně `host_metrics`.
- Každá doména má vlastní tabulky a indexy `(enabled, next_check_at, id)` a `(target_id, checked_at DESC)`.
- Žádné `github_jobs` pro jiné domény; tabulka má FK na `github_events`.
- AI výsledky pro nové domény, pokud budou potřeba, patří do doménovích tabulek vázaných na konkrétní check/probe, ne do obecné polymorfní tabulky.

## AI analýza

- Vstup: allowlistovaná část webhook payloadu + read-only GitHub kontext; generický sanitizátor omezuje stringy, pole, hloubku a klíče a redahuje texty.
- System prompt označuje kontext jako nedůvěryhodná data, zakazuje nástroje, síť, soubory a sekrety.
- Ollama: `http://<loopback-IP>[:port]`, bez path/query/credentials, bez proxy a redirectů, `stream=false`, `format=json`, omezená velikost odpovědi.
- Výstup: striktní 8 polí, severity enum, confidence 0–1, `requires_human_attention` boolean; neplatný výsledek je permanentní chyba.
- Běží přes `asyncio.to_thread`, aby neblokoval event loop; výsledek se ukládá do `github_incident_analyses` a může eskalovat prioritu notifikace.

Skutečné nedostatky: cache je klíčována pouze `delivery_id`; `context_sha256` se neporovnává při načtení, takže změna modelu/kontextu nespustí reanalýzu.

## Notifikační systém

- Priority: P1 > P2 > P3; výchozí cooldown P1=0, P2=5 min, P3=30 min; eskalace cooldown obchází.
- Dedupe přes UNIQUE `dedupe_key`; stejná/nižší priorita vytvoří pouze audit `duplicate`.
- Eskalace aktualizuje existující událost, mění prioritu a vytváří nové doručení.
- Claim používá `BEGIN IMMEDIATE`, `worker_id`, `lease_until` a `claim_token`; finish vyžaduje platný token.
- Retry: max 3 pokusy, base 5 s, cap 300 s; `retry_after` má přednost.
- Reconciliation kontroluje posledních 100 zpráv podle přesného footeru a autora; selhání může vést k duplicitě.
- ACK je idempotentní pouze pro `sent`/`acknowledged`; stav události se odvozuje z doručení.

Skutečné nedostatky:

- `claim_due_deliveries()` nefiltruje podle adapteru registrovaného v daném procesu. Dva nezávislé delivery procesy by si mohly navzájem „krást“ řádky. Před přidáním hlasového runneru je nutné přidat úzký adapter filter.
- Cooldown nefiltruje stav doručení; `dead` pokus může potlačit novou notifikaci ve stejném okně.
- Discord send a aktualizace stavu nejsou atomické; exactly-once nelze zaručit.

## Discord a budoucí hlasová komunikace

Současné Discord hranice:

- Token pouze v `/etc/jarvis/discord.env`; base URL pinuté na `https://discord.com/api/v10`; redirecty zakázány.
- ACK jen od ID v `JARVIS_DISCORD_ALLOWED_USER_IDS`; formát `!ack <id>` nebo `/ack <id>` s číselným delivery ID.
- Cursor v `discord_command_state`, lease a claim token brání současnému zpracování.

Budoucí hlas (neimplementováno):

- Samostatný proces s lokálním TTS/Piper a vlastním systemd unitem.
- Konzumuje stejné `notification_deliveries` jako Discord, nikoli nový event bus.
- Před nasazením hlasu musí být vyřešen adapter filter výše a bezpečnostní review pro audio zařízení.
- Hlasový vstup smí pouze potvrzovat/číst stav; žádné automatické akce bez lidského schválení.
- Telefonie je volitelná a vyžaduje samostatného providera a schválení.

## Konfigurace, oprávnění a bezpečnost

- Precedence: defaults → TOML → env; TOML je pouze pro ne-secret `app`, `server`, `database`.
- Fail-closed: loopback host, worker vyžaduje GitHub, lease pokrývá API/Ollama timeout, GitHub App ID/installation/key/secret, Ollama loopback URL, trusted HTTPS origins.
- Síť: žádný veřejný ingress; GitHub read-only a origin-checked; Ollama loopback; Discord pinned base.
- Services běží jako `jarvis` s `NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=strict`, `ProtectHome`, zápis pouze do `/var/lib/jarvis`.
- Deploy vyžaduje `JARVIS_DEPLOY_CONFIRM=DEPLOY`, čistou ne-main/master větev, Debian 13/aarch64/Python 3.13, interaktivní sudo.

Skutečné nedostatky: deploy nekontroluje deklarovaný mode `0640` env/config; `DISCORD_START=true` nepředkontroluje čitelnost discord env souboru; `/status` neověřuje kompletní schema; `/github/admin/status` pokrývá GitHub stav, ale není součástí deploy health skriptu.

## Provoz na Raspberry Pi 5

- `/opt/jarvis` aplikace, `/var/lib/jarvis` data, `/etc/jarvis` konfigurace/env, `/var/backups/jarvis` zálohy.
- `jarvis.service`: `MemoryMax=2G`, `CPUQuota=100 %`; `jarvis-discord.service`: `MemoryMax=512M`, `CPUQuota=50 %`.
- Ollama není systemd unit JARVISu; má vlastní externí proces a timeout 180 s s minimálním lease 900 s.
- Deploy: stop services → backup → staged install → migrace/validace **na živé DB** → swap adresářů → health → volitelný Discord start.
- Při selhání po migraci může vzniknout mixed state (schema 7 + starý kód); rollback musí obnovit koherentní sadu ze stejného backupu.
- Lokální WP-08 deployment rehearsal prošel 50/50 kontrol; skutečný Pi deploy ani Pi rehearšál nebyly provedeny. Kompatibilita je odvozena z metadat, testů a fake harnessu.

Budoucí monitory musí mít explicitní intervaly, timeouts, limity počtu cílů, SSRF-safe validaci a vlastní resource budget. Pokud budou běžet v samostatném procesu, je nutný nový systemd unit a aktualizace deploy politiky; žádné automatické opravy.

## Skutečné nedostatky versus budoucí požadavky

| Položka | Klasifikace | Postoj |
|---|---|---|
| Chybí web/server/network moduly, tabulky a endpointy | Budoucí požadavek | Neimplementovat v WP-02; připravit konkrétní migraci a moduly v novém balíčku |
| Chybí TTS/Piper a hlasové I/O | Budoucí požadavek | Pouze návrh; vyžaduje adapter filter, audio review a schválení |
| `claim_due_deliveries()` nefiltruje adapter | Skutečný nedostatek | Přidat úzký filter před jakýmkoli druhým delivery procesem |
| Cooldown ignoruje `dead` doručení | Skutečný nedostatek | Zvážit stavový filter v samostatném balíčku |
| `schema_phase` není ověřován proti `user_version` | Skutečný nedostatek | Přidat kontrolu do health/deploy validace |
| Retence DB dat | Vyřešeno | GitHub events 180 dní, notifikace 90 dní, audit bez mazání; runner defaultně vypnutý |
| Technické logy 30 dní | Částečně vyřešeno | Politika schválená; automatizovaná rotace mimo DB není implementována |
| Retenční timer není aktivní | Vědomé omezení | Nezapínat bez samostatného schválení; není to produkční automatika |
| Žádné live externí kontrakty a Pi deploy | Skutečné neověření | Bez schválení neprovádět; evidovat jako riziko |
| Obecný plugin systém/ABC pro monitory | Zbytečná abstrakce | Zavést pouze pokud konkrétní duplikace mezi dvěma doménami opravdu vznikne |

## Architektonická rozhodnutí

Klíčová rozhodnutí a jejich zdůvodnění jsou v `docs/project/ADR.md`:

- ADR-001: tenké core, domény oddělené, žádný plugin registry.
- ADR-002: notification outbox jako jediný integrační bod pro zdroje i kanály.
- ADR-003: doménově specifické tabulky a migrace, žádná polymorfní data model abstract.
- ADR-004: hlasový kanál až po adapter filteru a bezpečnostním review.
- ADR-005: Pi zůstává dvouslužbový (dvě trvalé služby) s neaktivním one-shot maintenance template, dokud nebude schválen samostatný monitor/audio proces.

## Konkrétní postup rozšíření a závislosti

1. **Před jakýmkoli monitorovacím kódem:** zbývá prohloubit `/status` a opravit adapter filter v notifikacích; validace `Settings` už byla opravena ve WP-09. Závislost: samostatný balíček, nikoli WP-02.
2. **Web monitoring (WP-10A, implementováno/default off):** config+validace → migrace 008/009 → `web_monitoring/` (safety/fetch/robots/extract/diff/service/pipeline/repo) → worker+lifecycle → local read-only admin → outbox notifikace → testy → deploy/migration validace. Žádná obecná monitorovací vrstva.
3. **Server/network monitoring:** analyzovat SSRF a oprávnění cílů, přidat vlastní tabulky a worker; sdílet pouze validační vzory a outbox.
4. **AI rozšíření:**nové domény dostanou vlastní analýzy vázané na konkrétní check/probe; Ollama zůstane lokální.
5. **Voice:** adapter filter → voice adapter/runner → lokální TTS → systemd unit a resource budget → bezpečnostní review; telefonie až samostatně.

## Pracovní balíček WP-02 – Architektura

- **Stav:** dokončeno 2026-11-29; žádná runtime změna.
- **Úkoly:** kompletní analýza core, API, DB, AI, notifikací, Discordu, konfigurace a Pi; oddělení skutečných nedostatků od budoucích požadavků; návrh rozšíření bez zbytečných abstrakcí.
- **Závislosti:** WP-01; WP-02 historicky vycházel z commitu `f37e5f8`, aktuální release candidate viz `PROJECT_STATUS.md`.
- **Požadované změny:** `02_ARCHITECTURE.md`, `ADR.md`, drobné faktické korekce `07_DEPLOYMENT_AND_ROLLBACK.md` a `08_COMMUNICATION_AND_VOICE.md`, aktualizace `00_INDEX.md`, `03_ROADMAP.md`, `PROJECT_STATUS.md`.
- **Testy:** lifecycle/handler/notification/Discord/DB a plná validace; výsledky v `PROJECT_STATUS.md`.
- **Kritéria dokončení:** architektura odpovídá kódu; rozdíl hotovo/plánováno je jasný; žádné nepodložené funkce.
- **Blokátory:** implementace rozšíření vyžaduje samostatné schválené balíčky; žádný z nich nebyl v WP-02 spuštěn.
- **Požadované schválení:** žádné pro dokumentaci; změna runtime architektury vyžaduje samostatné schválení.

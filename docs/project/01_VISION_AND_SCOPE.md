# 01 – Vision and Scope

## Vize

JARVIS má být lokální, bezpečný a postupně rozšiřitelný osobní monitorovací asistent pro Raspberry Pi 5. Má shromažďovat signály z vývojových, provozních a tržních zdrojů, analyzovat je lokálním AI modelem, připravovat doporučení a doručovat je člověku přehlednou notifikací. Kritické externí akce zůstávají pod lidskou kontrolou.

## Dlouhodobé cíle

1. **GitHub monitoring** – webhooky, bezpečná ingestion, durable queue, background worker, read-only kontext, audit. Stav: hotovo v kódu, lokálně testováno, ve výchozím stavu vypnuto, nenasazeno na Pi.
2. **Monitoring webových stránek** – kontrola dostupnosti, obsahu, změn a chyb. Stav: plánováno; neexistuje modul, konfigurace, tabulka ani endpoint.
3. **Monitoring serverů a sítě** – host/probe/port/latence, lokální metriky. Stav: plánováno; existuje pouze `psutil` sampling pro `GET /status`, ne generický server/network monitoring.
4. **AI analýza incidentů** – lokální Ollama, sanitizovaný kontext, přísně validovaný JSON výstup, uložení výsledku, eskalace priority. Stav: hotovo v kódu, výchozí `JARVIS_AI_ANALYSIS_ENABLED=false`.
5. **Notifikace a komunikace** – outbox, P1/P2/P3, dedupe/cooldown/escalation/retry/ACK. Stav: hotovo pro textové notifikace a Discord.
6. **Hlasový výstup a obousměrná komunikace** – TTS/Piper, hlasové ovládání. Stav: navrženo, neimplementováno; žádné závislosti ani moduly.
7. **Telefonní hovory** – volitelné budoucí rozšíření. Stav: pouze navrženo; žádný provider ani volání.
8. **Akcie, trhy a zprávy** – tržní data a související zprávy. Stav: plánováno, neimplementováno.

## Aktuální rozsah implementace

### Hotovo v kódu

- FastAPI aplikace na loopbacku s `/health`, `/status`, lokálními admin endpoints a vypnutým OpenAPI/docs.
- GitHub HMAC webhook ingestion, body limits, validace hlaviček, atomický záznam do `github_events`, `github_jobs`, `github_audit`.
- Leased worker s retries, backoffem, dead-letteringem, heartbeatem a shutdown release.
- Read-only GitHub App API klient s trusted origins, odmítnutím redirectů, redakcí chyb a rate-limit respektem.
- Lokální Ollama analýza s omezeným kontextem, prompt-injection obranou a strict JSON validací.
- Notification outbox s prioritami, cooldowny, eskalací, lease claims a ACK.
- Samostatný Discord runner s textovým odesíláním, `!ack`/`/ack`, persistentním cursorem a best-effort reconciliací.
- SQLite migrace 001–007, deployment šablony a testy rollbacku.
- Doménová retence DB dat: GitHub events 180 dní, notifikace 90 dní, audit bez automatického mazání; maintenance runner je defaultně vypnutý a timer není nainstalovaný.

### Rozpracované / částečné

- M8.2.5 reliability fixes jsou přítomny v kódu a testech a v názvu release commitu; v existující dokumentaci není samostatná sekce M8.2.5.
- Deployment je připraven jako šablona a rozsáhle testován s fake Pi harnessem; lokální WP-08 deployment rehearsal prošel 50/50 kontrol, ale skutečný Pi nebyl nasazen.
- Discord integrace je implementována, ale živé Discord API nebylo v tomto projektu voláno.
- Retence technických logů je schválená politika 30 dní; automatizovaná rotace není součástí DB retention runneru a nebyla implementována.

### Plánované nebo navržené

- Web monitoring, server/network monitoring, voice/TTS/Piper, obousměrná hlasová komunikace, telefonie, akcie/trhy/zprávy.
- Veřejné vystavení webhooku není navrženo jako součást bezpečného výchozího režimu.

## Priorita budoucích domén (rozhodnutí WP-01)

Pořadí vychází z existujícího GitHub/AI/outbox základu, přidané hodnoty a minimálního nového bezpečnostního rizika. Není to implementační plán; každá doména bude mít samostatný balíček a bude vyžadovat schválení podle svého rozsahu.

1. **Web monitoring** – nejbližší napojení na notification outbox, nízké provozní riziko.
2. **Server/network monitoring** – doplnění lokálního provozního přehledu nad existující `/status`.
3. **AI rozšíření** – korelace napříč zdroji, stále lokálně a bez externích akcí.
4. **Voice/TTS/Piper a obousměrný hlas** – vyžaduje audio stack a nový bezpečnostní review.
5. **Akcie, trhy a zprávy** – pouze read-only data, žádné obchodování.
6. **Telefonie** – volitelné, největší externí a regulační riziko; pouze po samostatném schválení.

## Hranice systému

JARVIS může:

- číst, analyzovat, shrnovat, doporučovat, připravovat akce a upozorňovat člověka;
- udržovat interní stav v SQLite a lokálních auditních záznamech;
- odesílat textové notifikace do povoleného Discord kanálu, pokud je explicitně nakonfigurován.

JARVIS nesmí bez výslovného lidského schválení:

- měnit produkční systém, služby nebo konfiguraci;
- provádět externí akce nad rámec už nakonfigurovaného read-only odběru a textového odesílání;
- opravovat produkční incidenty automaticky;
- zapnout obchodování ani žádné finanční transakce;
- manipulovat se skutečnými secrets v repozitáři ani v assistant relaci.

## Non-goals

- Žádný cloudový účet ani externí orchestrátor jako podmínka provozu.
- Žádné veřejné API bez samostatného bezpečnostního návrhu a schválení.
- Žádné automatic repair/auto-fix.
- Žádné skladování přístupových tokenů v SQLite nebo v repozitáři.
- Žádné „exactly-once“ tvrzení pro Discord; API neposkytuje idempotency key.

## Pracovní balíček WP-01 – Vize a rozsah

- **Stav:** dokončeno 2026-11-29.
- **Úkoly:** sjednotit rozpornou dokumentaci o AI, monitoringu a milnících; udržovat capability matrix výše; oddělovat hotové od plánovaného; rozhodnout, které budoucí domény dostanou přednost.
- **Závislosti:** žádné; WP-01 historicky vycházel z commitu `f37e5f8`; aktuální release candidate viz `PROJECT_STATUS.md`.
- **Požadované změny:** aktualizovány `README.md`, `deploy/README.md`, rehearšálová dokumentace, `00_INDEX.md`, `07_DEPLOYMENT_AND_ROLLBACK.md`, `03_ROADMAP.md`, `PROJECT_STATUS.md` a tento soubor; žádné funkční změny.
- **Testy:** statické testy dokumentace v `tests/test_deployment_preparation.py`, deploy safety/behavior testy a plná validace.
- **Kritéria dokončení:** splněno – žádné protichůdné tvrzení o AI/monitoringu; matrix odpovídá kódu; validace prošla.
- **Blokátory:** vyřešeny – starý drift opraven a priorita budoucích domén je zaznamenána výše.
- **Požadované schválení:** nebylo třeba; žádné funkční ani produkční změny nebyly provedeny.

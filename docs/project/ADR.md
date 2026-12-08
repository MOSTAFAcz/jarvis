# Architecture Decision Records

Tento soubor shrnuje klíčová architektonická rozhodnutí pro JARVIS. Status `accepted` znamená, že rozhodnutí odpovídá současnému kódu nebo je přijatým pravidlem playbooku. Status `proposed` znamená návrh pro budoucí balíček, který nebyl implementován.

## ADR-001: Tenké core, domény oddělené, žádný plugin registry

- **Status:** accepted
- **Kontext:** `src/jarvis/core/` aktuálně obsahuje konfiguraci, lifecycle, logging/redakci a sampling pro `/status`. Domény GitHub, analýzy, notifikací a Discordu mají vlastní moduly.
- **Rozhodnutí:** Core zůstane omezeno na sdílené služby. Nové domény (web, server, network, voice, market) budou mít vlastní moduly a repository; nebude se zavádět service locator ani plugin registry.
- **Proč:** Současný kód je malý a čitelný. Generický registr by přidal nepřímou vrstvu bez prokázané duplicity kódu.
- **Konsekvence:** Nový zdroj musí explicitně zapojit lifecycle, config a notifikace; to je žádoucí.
- **Závislosti:** samostatný balíček pro každou novou doménu.

## ADR-002: Notification outbox jako jediný integrační bod

- **Status:** accepted
- **Kontext:** API proces nemá Discord token; Discord runner je jediný proces, který zná credentials. `notification_events` a `notification_deliveries` fungují jako durable outbox.
- **Rozhodnutí:** Všechny budoucí zdroje i kanály komunikují přes tento outbox. Zdroj vytvoří událost se svým `source`, `source_key`, `dedupe_key`, prioritou a textem. Kanál ji převezme přes claim/lease.
- **Proč:** Už existuje funkční failure model, retry, dedupe a audit. Nový event bus by duplikoval zodpovědnosti.
- **Konsekvence:** Přidání kanálu vyžaduje úzký adapter filter v `claim_due_deliveries()`; bez něj mohou dva runnery krást řádky.
- **Závislosti:** oprava adapter filteru před jakýmkoli druhým delivery procesem.

## ADR-003: Doménově specifické tabulky a migrace, žádná polymorfní data

- **Status:** accepted
- **Kontext:** Současné schéma 7 má samostatné tabulky pro `github_events`, `github_jobs`, `github_audit`, analýzy a notifikace. Audity záměrně nemají cizí klíče, aby zůstaly append-only.
- **Rozhodnutí:** Budoucí monitory dostanou vlastní tabulky v migraci 008, např. `web_targets`, `web_checks`, `server_targets`, `server_probe_results`. Nevytváří se obecná `events` tabulka ani jednotná `analysis` tabulka s polymorfními FK.
- **Proč:** Každá doména má jiný lifecycle, jiné pole a jinou retenci. Polymorfismus by zkomplikoval integritu a dotazy.
- **Konsekvence:** Deploy skript a testy musí být aktualizovány, protože aktuálně tvrdě kontrolují verzi 7 a soubor 001–007.
- **Závislosti:** migrace 008 + aktualizace deploy validace.

## ADR-004: Hlasový kanál až po adapter filteru a bezpečnostním review

- **Status:** proposed
- **Kontext:** Voice/TTS/Piper, hlasové ovládání a telefonie nejsou implementovány. Současný systém má pouze Discord jako delivery kanál.
- **Rozhodnutí:** Voice bude samostatný konzument outboxu s lokálním TTS a vlastním systemd unitem. Hlasový vstup smí pouze číst stav a potvrzovat akce; externí provideri vyžadují samostatné schválení.
- **Proč:** Sdílení Discord runneru by propojilo tokeny a audio vrstvu; přidání nového konzumenta bez adapter filteru by narušilo claim/lease.
- **Konsekvence:** Před implementací je nutná oprava claim logiky a review přístupu k audio zařízením.
- **Závislosti:** ADR-002; bezpečnostní schválení; nový unit a resource budget.

## ADR-005: Pi zůstává dvouslužbový, dokud nebude schválen nový proces

- **Status:** proposed
- **Kontext:** `jarvis.service` a `jarvis-discord.service` jsou dvě trvalé služby s explicitními CPU/RAM limity a hardened nastavením. Ollama je externí lokální proces. Retenční maintenance je neaktivní one-shot systemd template, nikoli trvale běžící třetí služba. Žádný Pi deploy nebyl proveden.
- **Rozhodnutí:** Nové monitory ani hlas nespustíme jako další trvale běžící proces bez samostatného systemd unitu, limitů a aktualizované deploy politiky.
- **Proč:** Cílový hardware je omezený a současné limity jsou navrženy pro dvě trvalé služby. Neřízený třetí proces by ohrozil stabilitu.
- **Konsekvence:** Každý nový proces musí mít env/config, health signal, start policy a rollback test.
- **Závislosti:** samostatné schválení a rehearšál;

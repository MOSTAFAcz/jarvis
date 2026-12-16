# 00 – Index Project Playbooku

## Účel

Tento adresář je dlouhodobým zdrojem pravdy pro JARVIS. Umožňuje pokračovat v práci bez opakovaného vysvětlování architektury, cílů, bezpečnostních pravidel a historických rozhodnutí.

Pořadí čtení:

1. `AGENTS.md` v kořeni repozitáře.
2. `docs/project/PROJECT_STATUS.md`.
3. Tento soubor.
4. Konkrétní dokument `01`–`09` podle úkolu.
5. `ADR.md` při rozhodování o architektuře a budoucích rozšířeních.
6. `03_ROADMAP.md` vždy, když se mění stav nebo rozsah prací.

## Priorita zdrojů informací

Při rozporu platí toto pořadí:

1. Skutečný stav repozitáře a Git historie.
2. Implementovaný kód a testy.
3. Databázové migrace a deployment skript.
4. `docs/project/` playbook.
5. Starší `README.md`, `deploy/README.md` a rehearšálové poznámky.

Starší dokumentace obsahuje známý drift; WP-09 jej v rámci release review opravil tam, kde to nebylo v rozporu s historií.

## Ověřený stav po WP-09 (2026-12-08)

- Branch: `feature/m7-incident-analysis`.
- Release-candidate commit: viz aktuální `git log -1` a `PROJECT_STATUS.md` (WP-09 commity jsou uvedeny v STATUS).
- Working tree: čistý po dokončení WP-09 commitů.
- Aktuální schema verze: `7` (`app_meta.schema_phase='7'`).
- Poznámka: po WP-15 integraci je cílová schema verze `13` (`app_meta.schema_phase='13'`) na integrační větvi `wp/15-ai-extension-integration`.
- Lokální validace pracovního stromu i čistého checkoutu: `403 passed, 1 warning`.
- Raspberry Pi: tento release **není nasazen**; v tomto úkolu nebyl proveden žádný SSH/Pi zásah, takže produkční stav nebyl nezávisle ověřen.

Historické baseline (WP-01–WP-06) používaly tehdejší počty testů 370/378; nejsou aktuálním stavem release candidate.

## Mapa dokumentů a pracovních balíčků

| Dokument | Balíček | Téma |
|---|---|---|
| `01_VISION_AND_SCOPE.md` | `WP-01` | Vize, rozsah, hotové/plánované funkce |
| `02_ARCHITECTURE.md` | `WP-02` | Architektura, moduly, toky, API, DB |
| `03_ROADMAP.md` | `WP-03` | Roadmapa, balíčky, stav, závislosti |
| `04_DEVELOPMENT.md` | `WP-04` | Vývoj, Git, konfigurace, migrace |
| `05_TESTING_AND_QUALITY.md` | `WP-05` | Testy, kvalita, DoD, rehearšál |
| `06_SECURITY_AND_SAFETY.md` | `WP-06` | Bezpečnost, secrets, lidská kontrola |
| `07_DEPLOYMENT_AND_ROLLBACK.md` | `WP-07` | Pi deployment, zálohy, rollback |
| `08_COMMUNICATION_AND_VOICE.md` | `WP-08` | Notifikace, Discord, hlas, telefonie |
| `09_OPERATIONS_AND_TROUBLESHOOTING.md` | `WP-09` | Provoz, monitoring, incidenty |
| `ADR.md` | `WP-02` | Architektonická rozhodnutí a zdůvodnění |
| `PROJECT_STATUS.md` | – | Průběžný stav projektu |

## Pravidla používání

- Uživatel může zadat rozsah, např. `Proveď dokumenty 1–3` nebo `Pokračuj od posledního nedokončeného balíčku`.
- Rozsah znamená postupné splnění úkolů balíčků `WP-xx`, ne jen čtení dokumentů.
- Po každém balíčku se aktualizuje `PROJECT_STATUS.md` a `03_ROADMAP.md`.
- Při blokátoru, chybějícím schválení nebo bezpečnostní hranici se zastav.
- Nikdy se nepřeskakují bezpečnostní kontroly kvůli většímu rozsahu.
- Žádné commitování, pushování, Pi operace, externí akce, secrets, produkční změny ani automatické opravy bez výslovného schválení.

## Rychlý stav schopností

| Schopnost | Stav |
|---|---|
| GitHub webhook ingestion, queue, worker, read-only API | Hotovo, lokálně testováno; není nasazeno |
| AI analýza incidentů přes lokální Ollama | Hotovo v kódu, ve výchozím stavu vypnuto |
| Notification outbox, P1/P2/P3, dedupe, cooldown, eskalace, ACK | Hotovo |
| Discord textový odchozí bot s allowlistovaným ACK | Hotovo v kódu, živé API nebylo použito |
| Deployment templates, rollback, Discord start policy | Hotovo jako šablona a testy; lokální WP-08 deployment rehearsal 50/50 PASS; Pi nebyl nasazen |
| Retence DB dat (GitHub events 180 dní, notifikace 90 dní, audit bez mazání) | Implementováno a testováno; maintenance runner a timer jsou defaultně vypnuté/neinstalované |
| Technické logy 30 dní | Schválená politika; automatizovaná rotace není součástí DB runneru a nebyla implementována |
| Web monitoring | Implementováno v main (WP-12), lokálně ověřeno; Pi produkce neověřena (WP-13) |
| Server/network monitoring | Implementováno lokálně ve WP-14 worktree (default OFF), netestováno na Pi; migrační konflikt 011/012 s notification fixem nevyřešen |
| Voice/TTS/Piper, obousměrná hlasová komunikace | Plánováno/navrženo, neimplementováno |
| Telefonní hovory | Volitelné, pouze navrženo |
| Akcie, trhy, zprávy | Plánováno, neimplementováno |
| Automatické opravy a obchodování | Vědomě mimo rozsah; vyžadují lidské schválení, pokud vůbec |

## Známý drift v existující dokumentaci

- WP-01 sjednotil `README.md`, `deploy/README.md` a rehearšálový dokument s aktuálním kódem M7–M8.2.5; dřívější tvrzení, že AI není implementováno, již neplatí.
- Historické zmínky o `--only-binary=:all:` v deploy dokumentech jsou označeny jako podklad pro wheel-compatibilitu; aktuální skript používá `--prefer-binary`.
- Aktuální ověřený počet testů je `403 passed, 1 warning`; starší 370/369/378 jsou historické a nesmí se vydávat za aktuální baseline.
- Hostitelské absolutní cesty v testech byly odstraněny a čistý checkout prochází; WP-09 to ověřil.
- Raspberry Pi nebyl pro tento release nasazen; lokální rehearsal proběhl, ale produkční Pi zůstává neověřený.
- WP-02 opravil v playbooku popis swapu (`current` symlink → adresářová výměna), ACK syntaxi a chybné přiřazení API selhání do P1.
- WP-09 opravil `README.md` na interaktivní sudo, sjednotil `/health`/`/status` health kontrolu a opravil SQL/runbook detaily v `09`.
- `WP-08` v názvu dokumentu znamená Communication and Voice; uživatelský deployment rehearsal WP-08 je evidován v `PROJECT_STATUS.md`, nikoli v dokumentu `08`.

## Checklist před jakoukoli prací

- [ ] Stav Gitu a branch ověřeny.
- [ ] Playbook a STATUS přečteny.
- [ ] Rozlišeno hotové / rozpracované / plánované / navržené.
- [ ] Záměr je v souladu s bezpečnostními hranicemi.
- [ ] Známy závislosti a schválení.
- [ ] Po práci aktualizován STATUS a případně ROADMAP.

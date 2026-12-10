# 09 – Operations and Troubleshooting

## Provozní rozdělení

| Prostředí | Stav | Co je povoleno |
|---|---|---|
| Lokální checkout `/home/chlup/jarvis` | Aktivní, WP-09 release candidate, playbook commitnut | Čtení, testy, dokumentace, lokální simulace |
| Raspberry Pi | Release nenasazen; lokální rehearsal 50/50 PASS | Pouze operátor; asistent jen po explicitním schválení |
| Externí API GitHub/Discord/Ollama | Živé volání nebylo provedeno | Fake/test harness; externí akce jen po schválení |

## Denní kontrola operátora (read-only)

```bash
systemctl status jarvis.service --no-pager
systemctl status jarvis-discord.service --no-pager
curl -fsS http://127.0.0.1:8000/health
curl -fsS http://127.0.0.1:8000/status
curl -fsS http://127.0.0.1:8000/github/admin/status
```

Kontrolované hodnoty:

- `/health` vrací `ok` a verzi.
- `/status` hlásí DB healthy, rozumné CPU/RAM/disk a aktuální uptime.
- `/github/admin/status` odpovídá konfiguraci; jde o ruční kontrolu, není součástí deploy health skriptu (ten volá `/health` a `/status`). Pokud je GitHub vypnutý, endpoint může být nedostupný.
- `schema_version` a `schema_phase` jsou `7`.
- Žádné tokeny, klíče ani celá webhook těla v logách.

## Kontrola databáze

Pouze read-only, pokud to operátor povolí:

Na Pi **není `sqlite3` CLI**. Použij read-only Python z venv; příklad (spusť jako `jarvis` nebo s právy, která DB jen čtou):

```bash
.venv/bin/python - <<'PY'
import sqlite3
con = sqlite3.connect("file:/var/lib/jarvis/jarvis.db?mode=ro", uri=True)
for sql in (
    "PRAGMA user_version",
    "SELECT value FROM app_meta WHERE key='schema_phase'",
    "PRAGMA integrity_check",
    "SELECT status, COUNT(*) FROM github_jobs GROUP BY status",
    "SELECT state, COUNT(*) FROM notification_deliveries GROUP BY state",
):
    print(sql)
    print(con.execute(sql).fetchall())
con.close()
PY
```

Přípustné `github_jobs.status`: `queued`, `running`, `done`, `failed`, `dead`. Přípustné `notification_deliveries.state`: `queued`, `processing`, `sent`, `acknowledged`, `dead`; sloupec se jmenuje `state`, ne `status`. Při nesouladu `user_version` a `schema_phase` nebo `integrity_check != ok` zastav a považuj to za incident; neprováděj opravu bez schválení.

## Typické problémy

| Příznak | Pravděpodobná příčina | Postup |
|---|---|---|
| `/health` neodpovídá | Služba neběží, špatná loopback adresa, port | `systemctl status`, `journalctl`, ověř env/config; restart jen se schválením |
| `/status` vrací 503 | DB nedostupná nebo poškozená | Zkontroluj práva, WAL soubory, integrity; žádná automatická oprava |
| Webhook vrací 404 | `JARVIS_GITHUB_ENABLED=false` | Zkontroluj konfiguraci a admin status; zapnutí jen se schválením |
| Webhook vrací 400/401 | Špatný HMAC, tělo, UUID nebo hlavičky | Ověř GitHub secret, Content-Type, delivery ID; netestuj s reálným secretem v repozitáři |
| GitHub jobs zůstávají queued | Worker vypnutý, lease drift, retry backoff | Zkontroluj `JARVIS_GITHUB_WORKER_ENABLED`, worker heartbeat, audit; zasáhni jen po schválení |
| Context API failed | GitHub API výpadek, rate limit, špatný token | Zkontroluj audit a P2 notifikaci; systém hlásí neznámý stav, ne automatickou opravu |
| AI analýza chybí | `JARVIS_AI_ANALYSIS_ENABLED=false`, Ollama nedostupné, neplatný JSON | Zkontroluj log, audit `analysis_failed`, lokální Ollama URL; žádné veřejné endpointy |
| Notifications se nedoručují | Discord runner vypnutý, špatný kanál, token, retry/dead letter | Zkontroluj `jarvis-discord.service`, delivery status, audit; token nevkládejte do logu |
| Discord duplikáty | Historie nebyla dostupná, reconciliation selhal | Zkontroluj delivery message ID a audit `reconcile_unavailable`; salvage ručně |
| ACK nefunguje | Cizí user ID, špatný formát, starý cursor | Zkontroluj allowlist, tvar `!ack <id>` / `/ack <id>` s číselným ID doručení, command state |
| Migrace selhala | Nesoulad verze, interrupted transaction, disk | Zastav deploy, zachovej log a backup, proveď rollback jen po schválení |
| Vysoké CPU/RAM | Worker, Ollama nebo Discord retry smyčka | Zkontroluj systemd limits a logy; Ollama je externí lokální proces, ne automaticky restartovat |

## Logování

- Logy musí být čitelné a redagované.
- Nikdy do nich nevkládej `JARVIS_DISCORD_BOT_TOKEN`, GitHub private key, webhook secret ani celý request payload.
- Při incidentu zachovej výpis logů, ale před sdílením jej zkontroluj.
- Audit tabulky jsou primární zdroj pro GitHub, notification a Discord události.

## Incident response

1. Zastav jakoukoli probíhající mutaci; asistent nesmí „opravit“ produkci sám.
2. Zaznamenej čas, příznaky, endpointy, log výňatky, poslední backup timestamp a fázi z `/var/backups/jarvis/<timestamp>/deployment-phase` (pokud existuje).
3. Urči vrstvu: API, DB, GitHub worker, AI, notification outbox, Discord, deploy/service.
4. Použij read-only kontroly výše.
5. Navrhni minimální opravu a požádej o schválení.
6. Po schválení proveď operaci operátorem; po každém kroku ověř health a audit. Pokud selhal deploy, preferuj použití zachovaných artefaktů z backupu a dodrž postup v `07_DEPLOYMENT_AND_ROLLBACK.md` (automatický rollback helper byl navržen pro sandbox; na Pi jej používej jen s pochopením rizik a po schválení).
7. Zapiš výsledek do `PROJECT_STATUS.md` a případně do `03_ROADMAP.md`.

## Deploy / rollback recovery artefakty (WP-11A)

- `deploy/rollback_remote.sh` je helper volaný z `deploy/deploy.sh` při chybě po mutacích (37 zakódovaných argumentů). Neuváděj, že byl ověřen na produkčním Pi.
- Typické zachované artefakty po selhání: `BACKUP_DIR`, `PREV_RELEASE`, `NEXT_RELEASE`, `UPLOAD_DIR` (podle toho, jak daleko deploy postoupil). Před mazáním ověř obsah a zálohu off-Pi.
- Při `rollback` selhání následuj whitelist v logu skriptu (cesty k artefaktům) a proveď ruční obnovu podle `07_DEPLOYMENT_AND_ROLLBACK.md`.

## Údržba

- Rotace secrets: pouze operátor; aktualizace env souborů a restart služeb po schválení.
- Zálohy: před každým deployem; backup považuj za citlivý, protože může obsahovat konfiguraci.
- Aktualizace Python/dependencies: nejdřív v lock souborech a testech, pak deploy; žádné přímé produkční `pip install`.
- Nová migrace: viz `04_DEVELOPMENT.md` a `07_DEPLOYMENT_AND_ROLLBACK.md`.

## Retenční údržba (WP-07A-3)

- Stav je **implementováno**, ale **nenainstalováno / neaktivováno**; výchozí `JARVIS_RETENTION_ENABLED=false`.
- Bez povoleného timeru se retence nespouští; i ruční `systemctl start jarvis-maintenance.service` při `false` pouze zaloguje `event=retention.disabled` a nic nemaže.
- Logy: `journalctl -u jarvis-maintenance.service --no-pager`; hledej `retention.github_cleanup.done`, `retention.notifications_cleanup.done`, `retention.completed`, případně `retention.*.error`.
- Politika: audit se nemaže, GitHub events 180 dní, notifikace 90 dní, `queued`/`processing` deliveries a `queued`/`running` jobs se chrání. Technické logy mají politiku 30 dní mimo DB; jejich automatická rotace není součástí tohoto runneru a nebyla implementována.
- Jakékoli zapnutí (`enable --now jarvis-maintenance.timer` a `JARVIS_RETENTION_ENABLED=true`) je produkční akce vyžadující výslovné schválení; před zapnutím ověř zálohu a `PRAGMA integrity_check`.

## Pracovní balíček WP-09 – Operations a troubleshooting

- **Stav:** dokončeno v rámci WP-09 release review (2026-12-08); runbooky opraveny, reálná Pi zkušenost chybí.
- **Úkoly:** doplnit provozní runbooky do reálného provozu; ověřit, že každý produkční krok má schválení; po Pi rehearšálu doplnit skutečné pozorování.
- **Závislosti:** `WP-07`, pro communication část `WP-08`.
- **Požadované změny:** `09_OPERATIONS_AND_TROUBLESHOOTING.md`, `PROJECT_STATUS.md`; žádné produkční změny bez schválení.
- **Testy:** tabletop průchod runbookem; opraveny SQL stavy a náhrada za chybějící `sqlite3` CLI; žádné live akce bez schválení.
- **Kritéria dokončení:** operátor může postupovat samostatně; produkční kroky mají schválení; známé incidenty mají postup; runbook odpovídá kódu.
- **Blokátory:** chybí zkušenost ze skutečného Pi provozu; technická log rotace 30 dní není automatizovaná.
- **Požadované schválení:** jakákoli produkční akce vyžaduje výslovné schválení.

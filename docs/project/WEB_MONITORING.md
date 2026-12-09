# Web Monitoring (WP-10A/10B, schema phase 10)

Stav: implementováno ve větvi `wp/10a-1-web-monitoring-schema`, **defaultně vypnuto**. Žádná aktivace workeru, Discordu, AI ani retention timeru.

## Architektura a integrační tok

```
Web Monitoring
  → Web Check / Incident Detection (pipeline.process_monitor)
  → Incident Analysis (WebMonitoringAnalyzer, volitelný Ollama)
  → NotificationEngine (enqueue_findings → notify)
  → Outbox (notification_events + notification_deliveries)
  → Discord Adapter (DiscordNotificationAdapter)
  → Discord
```

- Thin core + SQLite, žádný plugin framework.
- Jediný notifikační integrační bod je existující `NotificationEngine` / Outbox.
- Web monitoring nevykonává žádné automatické akce proti monitorovaným webům (pouze HTTP GET/HEAD podle policy).
- Diskord adapter je volitelný; pokud není k dispozici, používá se `OutboxOnlyAdapter` (zápis do outboxu bez odeslání).

## Datový model (008–010)

- `web_monitors` – konfigurace monitoru (URL, mode, interval, limity, `next_run_at`, `last_status`, `lease_until`, `lease_owner`).
- `web_monitor_state` – poslední stav/check metadata.
- `web_checks` – historie kontrol (výsledek, latence, HTTP status, error kind/detail, worker/attempt).
- `web_findings` – detekované změny/incidenty (`dedupe_key`, severity hint, `notified_at`).
- `web_audit` – auditní stopa (claim/release/recovery/check/finding/worker_error). **Audit se automaticky nemaže.**
- `web_monitoring_incident_analyses` (migrace 010, schema phase 10) – analýza findingů pomocí LLM (`finding_id`, `monitor_id`, `severity`, `category`, `summary`, `evidence_json`, `requires_human_attention`, `context_sha256`, `created_at`).
- Migrace: `008_web_monitoring.sql` (phase 8), `009_web_monitoring_leases.sql` (phase 9), `010_web_monitoring_incident_analyses.sql` (phase 10).

## Worker / lease / retry

- `src/jarvis/web_monitoring/worker.py` – async polling loop, omezená concurrency (`Semaphore`), claim přes DB, lease heartbeat renewal, graceful shutdown.
- `src/jarvis/web_monitoring/repository.py` – atomický `claim_due_monitor` (`BEGIN IMMEDIATE`, lease_until/owner), `renew_monitor_lease`, `release_monitor_claim`, `recover_expired_monitor_leases`.
- `next_run_at` je plán; `lease_until`/`lease_owner` chrání proti duplicitnímu zpracování.
- `pipeline.process_monitor()` před zápisem výsledků ověří vlastnictví lease; při ztrátě lease výsledky zahodí (`event=web_monitor.lease_lost`).
- Worker-side timeout/error mimo pipeline reschedule provede jen při vlastněném lease a zapíše audit `worker_error_rescheduled`.
- Zapojení lifecycle: pouze pokud `web_monitoring_enabled=true` a `web_monitoring_worker_enabled=true` (default false). Žádná další systemd služba.

## Incident Analysis (WP-10B)

- `src/jarvis/analysis/web_monitoring.py` – `WebMonitoringAnalyzer` analyzuje findings pomocí LLM (Ollama).
- Analýza je volitelná: pokud není klient k dispozici nebo selže, pipeline pokračuje s defaultní prioritou findingu.
- Analýza je idempotentní: stejné `finding_id` vrátí existující záznam.
- Výsledek analýzy může erhöšit prioritu notifikace (např. P2 → P1 při `severity=critical`).
- Ukládáno do `web_monitoring_incident_analyses` s odkazem na `finding_id`.
- Auditní záznam v `web_audit` (`web_monitoring_analysis_saved` / `web_monitoring_analysis_failed`).

## Notification flow (WP-10B)

- `pipeline.process_monitor()` volá `enqueue_findings()` → `NotificationEngine.notify()`.
- `NotificationEngine` řeší deduplikaci (dle `dedupe_key`), cooldown, eskalaci priority a vytvoření záznamů v outboxu.
- Každý finding má vlastní `dedupe_key` (např. `web:{monitor_id}:content_changed:{hash1}:{hash2}`), což zabraňuje duplicitním notifikacím.
- Priorita z analýzy může erhöht prioritu notifikace (např. `content_changed` = P2, ale analýza řekne `critical` → P1).
- Odesílání řeší samostatný Discord bot proces (`DiscordBotRunner`), který čte z outboxu a posílá přes `DiscordNotificationAdapter`.

## Read-only admin API (local-only)

- `GET /web/admin/status|monitors|checks|findings` (`src/jarvis/api/web_admin.py`), chráněno `require_local_admin`.
- Bounded pagination (`limit<=100`, `offset` bounded), jednoduché filtry.
- Redakce: nevystavuje `headers_json` hodnoty ani secrets, nevystavuje `response_fingerprint` ani finding `details_json`.

## Discord integrace

- `src/jarvis/communication/discord/` – adapter, bot, gateway, příkazy (ACK).
- Konfigurace přes env proměnné: `JARVIS_DISCORD_BOT_TOKEN`, `JARVIS_DISCORD_CHANNEL_ID`, `JARVIS_DISCORD_API_BASE_URL` (pouze `https://discord.com/api/v10`).
- Token se neukládá do DB ani logů (`repr=False`).
- Token se kontroluje při startu (`require_token()`; minimálně 20 znaků, žádné mezery).
- Discord je default-off (`discord_enabled=false` v nastavení).
- Zapojení v `core/lifecycle.py`: pouze pokud `discord_enabled=true` a `JARVIS_DISCORD_BOT_TOKEN` je nastaven.
- `DiscordNotificationAdapter` implementuje protokol `NotificationAdapter` (`send`, `find_message_id` pro reconcilaci).
- ACK přes `!ack <delivery_id>` příkaz v Discordu (pouze povolaní uživatelé).

## P1/P2/P3 mapování

- P1 (critical): `outage` finding s analýzou `severity=critical` a `requires_human_attention=true`.
- P2 (warning): `recovered`, `content_changed`, `status_changed`, `timeout` findings; analýza `severity=high/medium`.
- P3 (info): `blocked_by_policy` finding; analýza `severity=low` nebo bez analýzy.

## Retry a recovery

- `NotificationEngine.process_due()` claims deliveries s lease, pokouší se odeslat, při selhání naplánuje retry (exponenciální backoff, max 3 pokusy).
- Po vyčerpání pokusů je доставka označena jako `dead`.
- ACK přes Discord příkaz (`!ack <delivery_id>`) změní stav na `acknowledged`.
- Worker restart: `recover_expired_monitor_leases()` uvolní expirované leasy.
- Shutdown během zpracování: `WebMonitorWorker.stop()` čeká na dokončení inflight úkolů (s timeoutem).

## Bezpečnostní omezení

- SSRF: pouze http/https, blok privátních IP, DNS pinning, žádné cross-host redirecty.
- Sanitizace notifikací: `redact_text` pro všechny textové pole v Discord zprávách.
- Žádné interní URL, tokeny nebo citlivé údaje v notifikacích (`details_json` není zahrnut do zprávy).
- Auditní stopa: všechny akce (claim, finding, analysis, notification, ack) jsou zaznamenány.
- SQL bezpečnost: všechny dotazy používají parametry.
- Retention: nikdy se nemažou auditní záznamy, monitory, state ani aktivní/pending záznamy.

## Omezení

- Worker timeout ruší async task; blokující síťová práce běží v threadu a je omezena socket timeoutem/max-bytes/redirect limity.
- Worker-side reschedule bez pipeline checku zapisuje audit, ale nevytváří `web_checks` řádek.
- Admin monitor `status` filter je post-page nad bounded page.
- Ollama analýza je volitelná; při selhání se pokračuje s defaultní prioritou findingu.
- READY FOR INTEGRATION znamená pouze připravený lokální release candidate. Neznamená schválení merge, deploymentu ani aktivace služeb.

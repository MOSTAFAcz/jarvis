# Web Monitoring (WP-10A, schema phase 9)

Stav: implementováno ve větvi WP-10A, **defaultně vypnuto**. Žádná aktivace workeru, Discordu, AI ani retention timeru.

## Architektura
- Thin core + SQLite, žádný plugin framework.
- Jediný notifikační integrační bod je existující `NotificationEngine` / Outbox (`notification_events` + `notification_deliveries`).
- Web monitoring nevykonává žádné automatické akce proti monitorovaným webům (pouze HTTP GET/HEAD podle policy).

## Datový model (008/009)
- `web_monitors` – konfigurace monitoru (URL, mode, interval, limity, `next_run_at`, `last_status`, `lease_until`, `lease_owner`).
- `web_monitor_state` – poslední stav/check metadata (fail/success streak, last hash/excerpt/error).
- `web_checks` – historie kontrol (výsledek, latence, HTTP status, error kind/detail, worker/attempt).
- `web_findings` – detekované změny/incidenty (`dedupe_key`, severity hint, `notified_at`).
- `web_audit` – auditní stopa (claim/release/recovery/check/finding). **Audit se automaticky nemaže.**
- Migrace: `008_web_monitoring.sql` (schema phase 8), `009_web_monitoring_leases.sql` (lease sloupce + index + schema phase 9). Migrátor je idempotentní pro duplicitní additive-column retry.

## Worker / lease / retry
- `src/jarvis/web_monitoring/worker.py` – async polling loop, omezená concurrency (`Semaphore`), claim přes DB, lease heartbeat renewal, graceful shutdown.
- `src/jarvis/web_monitoring/repository.py` – atomický `claim_due_monitor` (`BEGIN IMMEDIATE`, lease_until/owner), `renew_monitor_lease`, `release_monitor_claim`, `recover_expired_monitor_leases`.
- `next_run_at` je plán; `lease_until`/`lease_owner` chrání proti duplicitnímu zpracování.
- `pipeline.process_monitor()` před zápisem výsledků ověří vlastnictví lease; při ztrátě lease výsledky zahodí (`event=web_monitor.lease_lost`).
- Worker-side timeout/error mimo pipeline reschedule provede jen při vlastněném lease a zapíše audit `worker_error_rescheduled`.
- Zapojení lifecycle: pouze pokud `web_monitoring_enabled=true` a `web_monitoring_worker_enabled=true` (default false). Žádná další systemd služba.

## SSRF / fetch safety
- `safety.py`: pouze http/https, bez credentials, blok localhost/private/link-local/reserved/multicast/unspecified IP; DNS resolve vrací jen veřejné IP; mixed public+private => reject.
- `fetcher.py`: připojení na pinned IP (`_PinnedHTTPConnection`), Host/SNI dle hostname; žádná druhá DNS rezoluce při connect. Redirecty max limit, cross-host redirect defaultně zakázán, redirect target znovu normalizován+DNS validován.
- Limity: timeout, max bytes (truncation), max redirects, žádné cookies/auth/JS.
- `robots.py`: conservative cache; chyba/5xx/401/403 => deny (krátká TTL), missing 4xx robots kromě auth => allow.

## Read-only admin API (local-only)
- `GET /web/admin/status|monitors|checks|findings` (`src/jarvis/api/web_admin.py`), chráněno `require_local_admin`.
- Bounded pagination (`limit<=100`, `offset` bounded), jednoduché filtry.
- Redakce: nevystavuje `headers_json` hodnoty ani secrets (`headers_configured` boolean), nevystavuje `response_fingerprint` ani finding `details_json`.

## Retention
- Default off (`JARVIS_RETENTION_ENABLED` explicitně truthy). Chybějící/neplatná hodnota = no-op.
- `retention_cleanup_web_monitoring()` maže jen staré `web_findings` s `notified_at` a staré `web_checks` bez reference z findings.
- Nikdy nemaže: `web_audit`, `web_monitors`, `web_monitor_state`, ani záznamy potřebné pro aktivní/pending práci.
- Schválená politika: audit bez automatického mazání; GitHub events 180 dní; notifications 90 dní; technické logy 30 dní (mimo DB); rozpracované záznamy se nemažou.

## Omezení
- Worker timeout ruší async task; blokující síťová práce běží v threadu a je omezena socket timeoutem/max-bytes/redirect limity. Nelze bezpečně násilně zabít Python thread bez větší architektonické změny.
- Worker-side reschedule bez pipeline checku zapisuje audit, ale nevytváří `web_checks` řádek (check row vzniká v pipeline po úspěšném vyhodnocení cesty).
- Admin monitor `status` filter je post-page nad bounded page (total je total základního dotazu; odpověď obsahuje `filtered_count`).

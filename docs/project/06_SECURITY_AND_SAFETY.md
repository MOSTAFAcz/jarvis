# 06 – Security and Safety

## Threat model

| Hrozba | Dopad | Implementovaná obrana |
|---|---|---|
| Neautorizovaný GitHub webhook | Vložení falešné události | HMAC-SHA256, body limit, UUID/event validace, endpoint 404 když vypnutý |
| Oversized/deep payload | DoS nebo RecursionError | Streamovaný body limit, max depth, odmítnutí JSON konstant |
| Token/JWT/private key únik | Ztráta účtu | Redakce v logách, auditech a chybách; secrets pouze z env; žádné tokeny v DB |
| Cizí GitHub API origin/redirect | Exfiltrace tokenu | Explicitní trusted origins, žádné proxy, redirect handler, GET-only kromě token POST |
| Prompt injection přes webhook data | Nebezpečná AI akce | System prompt zakazuje nástroje/sít/sekrety; kontext je untrusted data; strict JSON schema |
| Špatná AI odpověď | Chybné doporučení | Přesné pole, enum severity, confidence 0–1, boolean attention, bounded listy, non-retryable validation error |
| Duplicitní zpracování/GitHub | Dvojí akce | Atomický claim, lease, worker_id, attempt fence, `INSERT OR IGNORE`, duplicate audit |
| Duplicitní Discord doručení | Uživatel dostane dvě zprávy | Delivery footer reconciliation; poznámka: exactly-once není možné |
| Cizí ACK | Falešné potvrzení | `!ack`/`/ack` jen z `JARVIS_DISCORD_ALLOWED_USER_IDS`, actor v auditě |
| Admin endpoint přes proxy | Obcházení local-only | Socket peer loopback, odmítnutí forwarded/proxy headers, `proxy_headers=False` |
| Poškozená DB/migrace | Ztráta dat | Transakce per soubor, WAL, backup před deployem, integrita a version check |
| Backup se secrets | Únik při kopírování | Backup je považován za citlivý; operátor jej musí bezpečně přenést; v repozitáři žádné secrets |

## Secrets

- Repozitář obsahuje pouze šablony: `.env.example`, `deploy/jarvis.env.example`, `deploy/jarvis-discord.env.example`.
- `JARVIS_DISCORD_BOT_TOKEN=` je v šabloně prázdný.
- GitHub App privátní klíč je referencován cestou; oprávnění souboru se kontroluje při startu a JWT konstrukci.
- Webhook secret se nikdy neukládá do DB ani logů; kontrola v `tests/test_logging.py` a `test_github_webhook.py`.
- Testovací tokeny v repozitáři jsou syntetické fixture, ne skutečné credentials.
- `.gitignore` vylučuje `.env*`, `*.pem`, klíče, DB soubory a cache.

## Oprávnění a izolace

- API běží na loopback IP; hostname a ne-loopback adresy jsou odmítnuty.
- Admin endpointy jsou local-only a skryté z OpenAPI.
- Uvicorn nepřepisuje proxy hlavičky.
- Systémové jednotky používají `NoNewPrivileges=yes`, `PrivateTmp=yes`, `ProtectSystem=strict`, `ProtectHome=yes`; data mají `ReadWritePaths=/var/lib/jarvis`.
- API proces nemá Discord token; používá `OutboxOnlyAdapter`.
- Discord proces má vlastní env soubor a přísně pinutý API base URL.

## AI bezpečnost

- Ollama endpoint musí být lokální IP přes HTTP, bez credentials, path, query nebo fragmentu.
- Klient zakazuje proxy a redirecty, omezuje velikost odpovědi a očekává JSON.
- Kontext je omezen počtem znaků, hloubkou, počtem klíčů a položek; texty jsou redagovány.
- System prompt výslovně zakazuje spouštění příkazů, volání API, síť, úpravu souborů a vydávání secretů.
- Výsledek analýzy je striktně validován; neplatný výsledek je ne-retryable chyba, ne automatická akce.
- `requires_human_attention` a `critical` se mapují na P1.

## Webhook bezpečnost

- HMAC se ověřuje před zpracováním těla.
- Body limit se kontroluje z `Content-Length` i streamově.
- Delivery ID musí být UUID; event má explicitní regex; payload musí být objekt bez nebezpečných JSON konstant.
- Installation ID se kontroluje proti payloadu, uloženému záznamu a konfiguraci.
- Podporované eventy jsou explicitní seznam; ostatní jsou bezpečně ignorovány.
- Audit záznamy jsou redagovány a omezené; replays nevytvářejí neomezený audit.

## Síťová bezpečnost

- GitHub API: HTTPS, trusted origin, žádné proxy, cross-origin redirect odmítnut, maximální velikost odpovědi, rate limit respektován.
- Discord API: `https://discord.com/api/v10`, žádné redirecty, `Authorization: Bot <token>` pouze do této URL, bounded response, retry_after respektován.
- Žádné veřejně vystavené porty; deployment počítá s loopback vazbou.
- Telefonie, voice provideri a tržní API zatím neexistují; jejich přidání vyžaduje nový bezpečnostní review.

## Retention maintenance (WP-07A-3)

- Retence běží jako oddělený jednorázový proces `python -m jarvis.maintenance.retention`; žádné veřejné porty, žádná externí API.
- **Defaultně vypnuto:** `JARVIS_RETENTION_ENABLED` musí být explicitně `true`/`1`/`yes`/`on`. Chybějící, prázdná nebo neplatná hodnota znamená žádné volání cleanupu a žádné `DELETE`; rozhodnutí je v runneru, nezávisle na systemd.
- Znovupoužívá schválenou politiku: GitHub events 180 dní (rozpracované `queued`/`running` jobs se nemažou), notifikace 90 dní (`queued`/`processing` deliveries se nemažou), `github_audit`/`notification_audit` se nikdy nemažou. Technické logy mají politiku 30 dní; rotace je mimo DB a není tímto runnerem automatizovaná.
- Selhání jedné domény se zaloguje (`event=retention.*.error`) a druhá se přesto vyhodnotí; výsledný exit kód je nenulový.
- systemd `jarvis-maintenance.service` + `.timer` jsou pouze šablony; nejsou nainstalované, povolené ani spuštěné. Instalace/aktivace vyžaduje schválení.

## Lidské schválení

Implementováno:

- Jedinou interaktivní „akcí“ je ACK notifikace z allowlistovaného Discord účtu; mění stav notifikace, ne systém.
- Notifikační texty výslovně říkají, že je vyžadováno lidské přezkoumání a nebyla provedena automatická akce.
- GitHub API je read-only; analýza pouze doporučuje.

Vyžadováno vždy:

- commit/push,
- Pi/SSH/deployment,
- produkční konfigurace nebo služby,
- skutečné secrets,
- externí reálné akce mimo již nakonfigurovaný read-only odběr a textové notifikace,
- automatické opravy produkce,
- finanční obchodování.

## Reziduální rizika

- Discord doručení „právě jednou“ není zaručeno; při nedostupné historii může vzniknout duplikát.
- API failure notifikace je dedupovaná per event/repo; opakovaný výpadek může být dočasně potlačen.
- Živé HTTP kontrakty GitHub/Discord/Ollama nejsou testovány.
- Deployment nebyl proveden na skutečném Pi; lokální rehearsal 50/50 PASS, ale mixed-state riziko (schema 7 + starý kód) zůstává.
- Retenční timer je neaktivní; dokud operátor nepovolí timer i `JARVIS_RETENTION_ENABLED=true`, DB data rostou bez automatického mazání.
- Automatická rotace technických logů na 30 dní není implementována; politika je schválená, ale provozní důkaz chybí.
- ARM64/Python 3.13 wheel dostupnost pro cílový Pi nebyla v tomto prostředí reálně ověřena.

## Provedené kontroly (2026-12-06, branch `feature/m7-incident-analysis`, commit `f37e5f8`)
- Secrets scan (repo, bez `.venv/.git/node_modules`): nalezeny pouze syntetické/fixture hodnoty v testech (např. `tests/test_analysis.py`, `tests/integration/conftest.py`, `tests/test_github_admin.py`) a prázdné/example hodnoty v šablonách (`.env.example`, `deploy/jarvis.env.example`, `deploy/jarvis-discord.env.example`); žádné skutečné credentials/private klíče v kontrolovaných souborech.
- Redakce: `src/jarvis/core/redaction.py` pokrývá GitHub tokeny/pat, PEM bloky, `Authorization`/`token=`, JWT-like řetězce; chování odpovídá dokumentovanému threat modelu.
- Loopback / host / admin: `src/jarvis/core/config.py` vyžaduje loopback host a loopback HTTP Ollama URL bez cesty/credentials; `src/jarvis/api/local_only.py` odmítá non-loopback klienty a přítomnost proxy/forwarded hlaviček (403), admin router je local-only a mimo OpenAPI.
- Trusted origins (GitHub API): `src/jarvis/github/origins.py` + konfigurace vynucují HTTPS trusted origins, bez credentials v URL, cross-origin redirecty odmítnuty.
- Validace (spuštěno v rootu `/home/chlup/jarvis`, 2026-12-06): `bash -n deploy/deploy.sh` OK; `.venv/bin/ruff check .` OK (All checks passed); `git diff --check` OK (bez výstupu). Plná sada: `.venv/bin/python -m pytest -q --override-ini addopts=` → **378 passed, 1 warning** (`StarletteDeprecationWarning: Using httpx with starlette.testclient is deprecated`, pochází z `fastapi.testclient`), v **132.22s (0:02:12)**, exit code **0** (log uložen lokálně např. `/tmp/jarvis-wp06-pytest-final.txt`).

## WP-09 ověření (2026-12-08)

- Static: `bash -n deploy/deploy.sh`, `.venv/bin/ruff check .`, `git diff --check` prošly.
- Full pytest v pracovním stromu i čistém checkoutu: **403 passed, 1 warning**, exit code 0.
- Retenční import a testy: `jarvis.maintenance.retention` se importuje bez chyby; `tests/test_retention_maintenance.py` 14/14.
- Secrets review: WP-09 diff a untracked dokumentace neobsahují reálné credentials; backup zůstává citlivý a mimo repo.
- Žádné nové migrace, žádná produkční změna, žádné Pi/SSH/deploy akce.

## Pracovní balíček WP-06 – Security and safety

- **Úkoly:** dokončit secrets scan, ověřit redakci, loopback, trusted origins, systemd hardening a human approval hranice; opravit reálné nálezy minimální změnou.
- **Závislosti:** `WP-01`, `WP-02`, `WP-05`.
- **Požadované změny:** tato dokumentace; testy/kód jen při nálezu (žádný kód/test změněn, žádný reálný nález).
- **Testy:** plná validace, secrets scan, kontrola `git diff` — splněno (viz výše).
- **Kritéria dokončení:** žádné skutečné secrets v repozitáři; bezpečnostní kontroly zdokumentovány; rizika evidována. **Splněno.**
- **Stav:** **dokončeno (closed)** 2026-12-06. Bez změn runtime kódu/testů/schema/konfigurace. Žádný commit/push/SSH/Pi/deploy/externí akce.
- **Blokátory (reziduální):** live kontrakty GitHub/Discord/Ollama netestovány; Discord duplicate risk; Pi nenasazen.
- **Požadované schválení:** bezpečnostní kódové/politické změny a externí akce vyžadují schválení (nepoužito).

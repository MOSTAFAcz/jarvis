# 07 – Deployment and Rollback

## Cílové prostředí

- Raspberry Pi 5, Debian 13 `trixie`, `aarch64`, Python 3.13 v systémovém venv.
- Lokální checkout: `/home/chlup/jarvis`.
- Cílová aplikace: `/opt/jarvis`.
- Data: `/var/lib/jarvis`.
- Env a config: `/etc/jarvis`.
- Zálohy: `/var/backups/jarvis`.
- Služby: `jarvis.service` (API + GitHub worker) a `jarvis-discord.service` (Discord bot).

Stav ke dni 2026-12-08: WP-09 release candidate **není nasazen na Pi**. Lokální WP-08 deployment rehearsal s fake Pi harnessem prošel 50/50 kontrol; tato dokumentace vychází z repozitáře, testů a tohoto rehearsalu, ne z reálného Pi provozu.

## Kdo může deployovat

- Deploy smí provádět pouze operátor s fyzickým/potvrzeným přístupem na Pi.
- Asistent nesmí bez výslovného schválení použít SSH, sudo, rsync, systemctl ani jinak měnit Pi.
- Před mutujícími kroky je vyžadováno jasné schválení uživatele.
- Sudo je interaktivní; skript nesmí být spouštěn s nevyřešeným heslem.

## Předpoklady

- Čistý checkout na schválené větvi; `master` a `main` jsou odmítnuty.
- `PI_HOST` nastavený operátorem.
- `JARVIS_DEPLOY_CONFIRM=DEPLOY` jako explicitní pojistka.
- `JARVIS_DISCORD_START=true|false` podle toho, zda má být po deployi spuštěn Discord bot.
- Všechny požadované env soubory existují v `/etc/jarvis` s bezpečnými oprávněními.
- GitHub App private key je dostupný mimo repozitář.
- Disk má dostatek místa pro nový release i zálohu.
- Operátor zná postup rollbacku a má poslední backup timestamp.

## Tok deploy skriptu

1. **Preflight:** kontrola hostitele, větve, čistého checkoutu, Python verze, architektury, sudo, rsync, systemctl a curl. Instalace je Python-only; žádné npm/net optional dependencies.
2. **Kontrola env:** deploy skript env soubory **nevytváří ani nedoplňuje**; ověří pouze čitelnost a oprávnění existujících `jarvis.env` a `jarvis-discord.env` a přítomnost Discord proměnných. Chybějící soubor je blokátor pro operátora.
3. **Záloha:** timestampovaná záloha databáze, konfigurace a aktuálního release do `/var/backups/jarvis`.
4. **Staging:** nový kód je nainstalován do samostatného release adresáře `.venv.next-<timestamp>`; starý release zůstává nedotčen.
5. **Validace:** syntaxe skriptu, kontrola souborů, migrace na schema 13, `PRAGMA integrity_check`, kontrola `user_version` a `schema_phase`.
6. **Swap:** adresářová výměna `/opt/jarvis.next-*` → `/opt/jarvis` a `/opt/jarvis` → `/opt/jarvis.prev-*`; systemd units zůstávají stabilní. Přepnutí není odolné vůči výpadku napájení uprostřed swapu.
7. **Start/health:** start `jarvis.service`; deploy health skript kontroluje `/health` a `/status`. `/github/admin/status` je samostatná ruční kontrola po startu, není součástí health skriptu. Poté volitelný start `jarvis-discord.service`.
8. **Dokončení:** záznam výsledku, logy bez secrets, evidence v provozní dokumentaci.

## Discord politika

- API proces nikdy nedrží Discord token; zapisuje pouze do notification outboxu.
- Discord se spouští jen když operátor explicitně nastaví `JARVIS_DISCORD_START=true`.
- Skript testuje chování pro `true`, `false` i chybějící hodnotu.
- Po startu se ověří, že bot běží, ale živé API volání nebylo v tomto projektu provedeno.
- Při podezření na duplicitní doručení se použije reconciliation a audit; žádné „přesně jednou“ tvrzení.

## Databáze během deploye

- Před migrací se vytvoří záloha.
- Migrace se aplikují transakčně, jedna SQL migrace v jedné transakci.
- Cílová verze je `PRAGMA user_version = 13` a `app_meta.schema_phase = '13'`.
- Při selhání migrace se swap nesmí považovat za úspěšný; je nutné zastavit a analyzovat backup.
- Pokud je detekován mix starého kódu a nového schema 13, považuje se to za incident.

## Volitelná retenční údržba (WP-07A-3)

Retence DB dat je implementovaná, ale **není součástí deploye** a je **vypnutá**. Politika: GitHub events 180 dní, notifikace 90 dní, audit bez mazání, technické logy 30 dní mimo DB. Automatická rotace technických logů není součástí tohoto runneru.

- `deploy/deploy.sh` soubory `jarvis-maintenance.service`/`.timer` neinstaluje, nepovoluje ani nespouští.
- Šablony jsou v `deploy/jarvis-maintenance.{service,timer}`; `deploy/jarvis.env.example` obsahuje `JARVIS_RETENTION_ENABLED=false`.
- Ruční instalace až po schválení:
  1. `install -m 0644 deploy/jarvis-maintenance.service /etc/systemd/system/`
  2. `install -m 0644 deploy/jarvis-maintenance.timer /etc/systemd/system/`
  3. `systemctl daemon-reload`
  4. `systemctl enable --now jarvis-maintenance.timer`
- Pouhé povolení timeru nic nemaže, dokud je `JARVIS_RETENTION_ENABLED=false`. Mazání začne až po nastavení `true` v `/etc/jarvis/jarvis.env` (a restartu timeru / `systemctl start jarvis-maintenance.service`).
- Jednorázová kontrola: `systemctl start jarvis-maintenance.service` a `journalctl -u jarvis-maintenance.service`; očekávané eventy `retention.disabled` nebo `retention.completed`.
- Vypnutí: `systemctl disable --now jarvis-maintenance.timer`; volitelně odstranit unit soubory.
- Služba běží jako `jarvis`, `ReadWritePaths=/var/lib/jarvis`, žádné veřejné porty.

## Rollback (automatizovaný pomocník + ruční dohled)

**Implementace (WP-11A, ověřeno v izolovaných sandbox/testech, ne na reálném Pi):**
- `deploy/deploy.sh` před přerušením po mutacích volá `rollback_and_verify()` přes `ssh -t <PI_HOST> sudo bash -s <37 encoded args> < deploy/rollback_remote.sh`. Argumenty jsou předány pozicně (prázdná hodnota = `__EMPTY__`), bez interpolace do vzdáleného shell řetězce.
- `deploy/rollback_remote.sh` provádí validaci cest/názvů/flagů, kontrolu archivních členů a checksumů/sha256 jednotek, obnovu do dočasného staging prostoru a následné nasazení podle fáze (no-mutation vs. restore-all při migraci/swapu/změně jednotek). Výstupy zahrnují `service_state_verified` / `rollback_verified` podle cesty.
- Backup metadata v `/var/backups/jarvis/<timestamp>/` (např. `deployment-phase`, state env) řídí chování; zálohy zůstávají v `BACKUP_DIR` (0700/0600), citlivé obsahy (env/config) se nesmí kopírovat mimo schválené úložiště.
- Při selhání rollbacku skript ponechá artefakty (`BACKUP_DIR`, případně `PREV_RELEASE`, `NEXT_RELEASE`, `UPLOAD_DIR`) a instrukce pro ruční zásah; po úspěšném rollbacku + verify se dočasné cesty v definované cestě upravují/mazají podle implementace.

**Ruční postup (obecný, pro incident / pokud automatický rollback selhal):**
1. Zastav `jarvis-discord.service`, pokud běží (se schválením operátora).
2. Zastav `jarvis.service`.
3. Obnov předchozí release z `/opt/jarvis.prev-*` nebo z koherentní sady ze zálohy; při mixed-state používej kód + DB + config ze stejného `BACKUP_DIR`.
4. Obnov konfiguraci/databázi ze zálohy jen pokud to odpovídá zjištěné fázi; vždy ověř `PRAGMA integrity_check`, `user_version`, `app_meta.schema_phase`.
5. Spusť `jarvis.service` a ověř `/health`, `/status`, očekávanou schema verzi pro daný kód.
6. Spusť Discord jen pokud byl dříve spuštěný a operátor to potvrdí.
7. Zapiš čas, důvod, backup timestamp, fázi z metadat a výsledek.

Žádné automatické rollbacky prováděné asistentem bez schválení. **Nevydávej výroky o ověření rollbacku na produkčním Pi** – ověření proběhlo pouze v izolovaném sandboxu testů.

## Historický rozpor dokumentace (vyřešeno v WP-01)

- `deploy/README.md` měl v názvu M7 a staré milestone znění; nyní je sjednocen na M7–M8.2.5 a historické zmínky jsou označeny jako historické.
- `docs/DEPLOYMENT_REHEARSAL_M6_1_11.md` uváděl branch `phase2/m4-m5-development` a `--only-binary=:all:`; nyní uvádí `feature/m7-incident-analysis` a `--prefer-binary`, přičemž původní přepínač je ponechán jen jako historický podklad wheel compatibility.
- Deploy operátor musí vždy věřit skriptu a aktuálnímu playbooku, ne historickým poznámkám.

## Pracovní balíček WP-07 – Deployment a Pi rehearšál

- **Stav:** lokální WP-08 deployment rehearsal dokončen (50/50 PASS); reálný Pi rehearsál/deploy nezačat.
- **Úkoly:** opravit deploy documentation drift; operátor provede rehearšál; ověřit backup, migraci, health, systemd a rollback; zapsat výsledek do STATUS.
- **Závislosti:** `WP-06` a explicitní schválení uživatele.
- **Požadované změny:** `deploy/README.md`, rehearšál, `07_DEPLOYMENT_AND_ROLLBACK.md`, `PROJECT_STATUS.md`; žádné produkční změny bez schválení.
- **Testy:** existující deploy behavior/safety testy a lokální fake Pi harness 50/50; na Pi read-only kontroly a poté schválené mutující kroky.
- **Kritéria dokončení:** Pi stav je zapsán s datem; backup a rollback ověřeny; health a schema odpovídají. Lokální rehearsal splněn, reálný Pi krok otevřený.
- **Blokátory:** release nenasazen; asistent nesmí SSH; sudo je interaktivní; ARM64/Python 3.13 wheel dostupnost je nutné ověřit na Pi.
- **Požadované schválení:** povinné před SSH, deployem, migrací na Pi, restartem služeb i rollbackem.

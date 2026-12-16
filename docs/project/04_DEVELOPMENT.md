# 04 – Development

## Struktura repozitáře

```text
.env.example                 lokální ne-secret výchozí env
.gitignore                   vyloučení env, klíčů, DB, cache
README.md                    přehled; WP-09 sjednotil sudo a deployment odkazy
pyproject.toml               balení, ruff, pytest
requirements*.lock.txt       pinned runtime/dev dependence
config/config.example.toml   ne-secret TOML šablona
deploy/                      systemd units, env šablony, deploy.sh, deploy README
docs/DEPLOYMENT_REHEARSAL... starší rehearšál operator-only
docs/project/                tento playbook
src/jarvis/                  implementace
tests/                       jednotkové, integrační a deploy behavior testy
```

## Lokální vývojové prostředí

- V tomto prostředí není `python` na `PATH`; používej `.venv/bin/python` a `.venv/bin/pytest`, `.venv/bin/ruff`.
- Setup podle README: `python3 -m venv .venv`, instalace z `requirements-dev.lock.txt` nebo `pip install -e ".[dev]"`.
- Při změně dependency vždy aktualizuj příslušný lock soubor a ověř, že deployment skript instaluje z `requirements.lock.txt`.

## Git pravidla

- Aktuální branch: `feature/m7-incident-analysis`.
- Poslední historický release commit: `f37e5f8`; aktuální WP-09 release-candidate HEAD viz `PROJECT_STATUS.md`.
- Před prací vždy: `git branch --show-current`, `git log --oneline -5`, `git status --short`.
- Žádný commit ani push bez výslovného schválení uživatele.
- Žádné `git reset`, `git clean`, `git checkout`, `git stash` ani `git rebase` bez výslovného schválení.
- Žádné `git add -A` ani `git add -u`; stageuj přesně pojmenované soubory.
- Commit message styl repozitáře je konvenční, např. `chore(release): ...`, `fix(deploy): ...`, `test(db): ...`.
- Před commitem vždy zkontroluj `git diff`, `git diff --check`, seznam staged souborů a secrets.
- Po dokončení fáze aktualizuj `PROJECT_STATUS.md` a `03_ROADMAP.md`.

## Zásady změn

1. Nejdřív pochop existující implementaci a testy.
2. Zvol nejmenší bezpečnou změnu; žádný zbytečný refactoring.
3. Zachovej zpětnou kompatibilitu a data.
4. Nová funkce nesmí obejít bezpečnostní kontroly ani lidské schválení.
5. Každá funkční změna musí mít test.
6. Každá změna konfigurace musí být zdokumentována v env šabloně a v playbooku.
7. Pokud narazíš na blokátor, zastav a navrhni alternativu.

## Konfigurace

- Precedence: defaults → TOML → `JARVIS_*` environment.
- TOML obsahuje pouze `[app]`, `[server]`, `[database]` ne-secret hodnoty.
- Secrets nikdy do repozitáře, logů, audit detailů ani DB; pouze protected env soubory/process environment.
- Nové env klíče musí být přidány do `.env.example`, příslušné deploy env šablony, validace v `core/config.py` a testů.
- GitHub i AI jsou ve výchozím stavu vypnuté; Discord startuje jen explicitně přes `JARVIS_DISCORD_START=true` při deployi.

## Migrace

- Migrace jsou soubory `NNN_popis.sql` v `src/jarvis/database/migrations`.
- `migrator.py` je aplikuje v pořadí, každý soubor v jedné transakci, a aktualizuje `PRAGMA user_version`.
- `app_meta.schema_phase` se udržuje ručně v SQL; aktuální hodnota je `13`.
- Down-migrace neexistují. Při selhání se spoléhá na transakci souboru a deploy zálohu.
- Nová migrace `013` musí:
  - zachovat všechna existující data,
  - mít test migrace z `12` na `13`,
  - mít test selhání a rollbacku,
  - být přidána do seznamu očekávaných migrací v deploy skriptu a testech,
  - být zdokumentována v `02`, `05`, `07` a `PROJECT_STATUS.md`.

## Práce s OpenCode a playbookem

- Vždy načti `AGENTS.md`, `00_INDEX.md`, `PROJECT_STATUS.md` a relevantní `01`–`09`.
- Pokud uživatel zadá rozsah balíčků, postupuj sekvenčně a po každém balíčku aktualizuj stav.
- Neopakuj hotové úkoly; ověř kód a testy dříve, než něco změníš.
- Bezpečnostní kontrolu nikdy nepřeskoč kvůli většímu rozsahu.
- Externí akce, Pi, secrets, produkce, commit a push vyžadují jasné schválení.

## Validační příkazy

```bash
bash -n deploy/deploy.sh
.venv/bin/ruff check .
git diff --check
.venv/bin/python -m pytest -q --override-ini addopts=
```

Baseline: `403 passed, 1 warning`. Warning je `StarletteDeprecationWarning` z `fastapi/testclient.py`.

## Pracovní balíček WP-04 – Development workflow

- **Stav:** dokončeno 2026-11-29; změny commitnuty ve WP-09 (2026-12-08).
- **Úkoly:** nahradit hostitelské absolutní cesty v testech přenositelnými fixture; sjednotit dokumentované příkazy; posílit validaci `Settings`; zpřesnit cleanup při selhání lifespanu; doplnit konkrétní checklist pro migraci 008.
- **Závislosti:** `WP-01`–`WP-03`; žádná závislost na Pi ani externích službách.
- **Požadované změny:** `src/jarvis/core/config.py`, `src/jarvis/core/lifecycle.py`, `tests/test_api.py`, `tests/test_legacy_app_startup.py`, `tests/test_migration_legacy_upgrade.py`, `tests/test_deployment_failure_simulation2.py`, tento soubor, `03_ROADMAP.md`, `PROJECT_STATUS.md`.
- **Testy:** relevantní config/CLI/legacy/deploy simulace/API testy tehdy 68 passed; plná validace tehdy 370 passed, 1 warning. WP-09 změny commitnuty (`883fa09`, `7f67ea4`, `265a750`); aktuální baseline 403 passed a čistý checkout prošel.
- **Kritéria dokončení:** splněno – commitované testy neobsahují `/home/chlup`; příkazy používají `.venv/bin`; přímá konstrukce `Settings` a `replace()` prochází stejnou validací jako `load_settings`; lifespan uklízí worker i při selhání startu; checklist migrace 008 je konkrétní.
- **Blokátory:** žádné v rozsahu WP-04. Legacy DB fixture je nyní syntetická a přenositelná.
- **Požadované schválení:** žádné pro lokální testy, dokumentaci ani změny validace/cleanupu.

### Přenositelnost testů

- Testy nesmí záviset na `/home/chlup`, konkrétním uživateli, absolutním backupu ani lokálním Pi kopii.
- Cesty k souborům v repozitáři se odvozují od `Path(__file__).resolve().parents[...]`, nikoli z pevného `/home/...`.
- Legacy DB fixture se vytváří synteticky v `tmp_path` se schématem verze 1 a tabulkou `app_meta`.
- Deploy simulace kopíruje `deploy/deploy.sh` z repozitáře, ne z `/home/chlup/jarvis`.
- Všechny příkazy v dokumentaci používají `.venv/bin/python`, `.venv/bin/pytest` a `.venv/bin/ruff`; holé `python`/`pytest`/`ruff` se nepoužívají.

### Validace Settings

- `Settings.__post_init__()` volá `_validate()` (hodnoty i GitHub validace), ne jen `_validate_values()`.
- Přímá konstrukce `Settings(...)` a `dataclasses.replace(...)` proto nemohou obejít GitHub validaci.
- `load_settings()` zůstává jediným místem pro precedence defaults → TOML → env; validace je stejná pro všechny vstupy.
- TOML parser čte jen povolené klíče; neznámé klíče se ignorují, proto je nutné při review kontrolovat diff konfigurace.

### Bezpečný cleanup

- `lifespan()` nejprve připraví `app.state`, pak v `try` inicializuje DB a spustí worker.
- Při selhání inicializace DB nebo startu workeru se v `finally` zastaví případně spuštěný worker.
- `app.state.worker`, `github_api`, `incident_analyzer` a `notification_engine` se v `finally` vždy resetují.
- Žádný nový cleanup framework se nezavádí; jde o úpravu stávajícího context manageru.

### Checklist pro budoucí migraci 008

Před vytvořením `008_*.sql`:

1. Zapsat konkrétní tabulky a indexy pro jednu doménu; žádná polymorfní `events` tabulka.
2. Ověřit, že migrace zachová všechna data a je idempotentní přes `CREATE TABLE IF NOT EXISTS` nebo ekvivalent.
3. Přidat migraci do `MIGRATIONS_DIR` a spustit `migrate()` na čisté DB i na kopii DB verze 7.
4. Přidat test `7 -> 8`, test selhání uprostřed migrace a test rollbacku ze zálohy.
5. Aktualizovat deploy skript: očekávaná verze, seznam migrací, `schema_phase`, `integrity_check`, health.
6. Aktualizovat testy deploy validace, aby očekávaly novou verzi a nový soubor.
7. Aktualizovat `02_ARCHITECTURE.md`, `04_DEVELOPMENT.md`, `05_TESTING_AND_QUALITY.md`, `07_DEPLOYMENT_AND_ROLLBACK.md` a `PROJECT_STATUS.md`.
8. Nevytvářet migraci 008 dříve, než je schválený balíček pro konkrétní doménu.

Migrace 008 zatím nebyla vytvořena.

# JARVIS – agent instructions

Tento soubor je stručný vstupní bod. Dlouhodobým zdrojem pravdy je `docs/project/00_INDEX.md` a dokumenty `01`–`09` v tomto adresáři.

## Před každým úkolem

1. Zjisti skutečný stav repozitáře: `git branch --show-current`, `git log --oneline -5`, `git status --short`.
2. Přečti `docs/project/00_INDEX.md`, `docs/project/PROJECT_STATUS.md` a relevantní dokument `01`–`09`.
3. Navazuj na existující implementaci; neopakuj hotovou práci.
4. Rozlišuj **hotové**, **rozpracované**, **plánované** a **pouze navržené**. Nové funkce nevymýšlej jako hotové.
5. Upřednostňuj jednoduché a funkční řešení; žádné zbytečné refaktoringy ani opakované kontroly bez důvodu.
6. Zachovávej zpětnou kompatibilitu, data a bezpečnostní hranice.
7. Po dokončené fázi aktualizuj `docs/project/PROJECT_STATUS.md` a `docs/project/03_ROADMAP.md`.
8. Eviduj rozhodnutí, rizika, závislosti a blokátory. Pokud něco nelze udělat, vysvětli proč a navrhni alternativu.

## Práce podle dokumentů 01–09

Dokumenty `01`–`09` odpovídají pracovním balíčkům `WP-01`–`WP-09`. Playbook `WP-08` znamená **Communication and Voice**; samostatný uživatelský „WP-08 deployment rehearsal“ je v tomto playbooku evidován pod deployment/release zápisy (`PROJECT_STATUS.md`, `07`), nikoli jako dokument `08`. Uživatel může zadat například:

- `Proveď dokumenty 1–3.`
- `Pokračuj dokumentem 4.`
- `Dokonči vše až po dokument 7.`
- `Pokračuj od posledního nedokončeného balíčku.`

Rozsah znamená **postupné dokončení úkolů všech balíčků v rozsahu**, ne jejich pouhé přečtení. Po každém balíčku aktualizuj stav. Při blokátoru nebo potřebě schválení se zastav. Nikdy nepřeskakuj bezpečnostní kontroly kvůli dokončení většího rozsahu.

## Nikdy bez výslovného schválení uživatele

- neprováděj `git commit` ani `git push`,
- nenasazuj změny na Raspberry Pi,
- nemanipuluj se skutečnými secrets,
- neprováděj reálné externí akce,
- nezapínej automatické obchodování,
- neprováděj automatické opravy produkčního systému,
- neměň produkční konfiguraci ani služby.

Všechny externí a produkční akce musí mít jasné schválení.

## Lokální validační baseline

Z kořene repozitáře (/home/chlup/jarvis):

```bash
bash -n deploy/deploy.sh
.venv/bin/ruff check .
git diff --check
.venv/bin/python -m pytest -q --override-ini addopts=
```

Stav po WP-09 (2026-12-08): branch `feature/m7-incident-analysis`, schema verze 7, **403 testů prošlo**, 1 neškodný `StarletteDeprecationWarning`, pracovní strom čistý a všechny změny commitnuté. Přesný release-candidate commit a výsledky čistého checkoutu jsou v `docs/project/PROJECT_STATUS.md`; Raspberry Pi tento release stále nemá nasazený. Politika technických logů je 30 dní, ale automatizovaná rotace není součástí DB retention runneru a v tomto rozsahu nebyla implementována.

## Odkazy

- `docs/project/00_INDEX.md` – rozcestník a pravidla používání
- `docs/project/PROJECT_STATUS.md` – aktuální stav
- `docs/project/01_VISION_AND_SCOPE.md` – vize a rozsah
- `docs/project/02_ARCHITECTURE.md` – architektura
- `docs/project/03_ROADMAP.md` – roadmapa a pracovní balíčky
- `docs/project/04_DEVELOPMENT.md` – vývoj
- `docs/project/05_TESTING_AND_QUALITY.md` – testy a kvalita
- `docs/project/06_SECURITY_AND_SAFETY.md` – bezpečnost
- `docs/project/07_DEPLOYMENT_AND_ROLLBACK.md` – deployment a rollback
- `docs/project/08_COMMUNICATION_AND_VOICE.md` – notifikace a hlas
- `docs/project/09_OPERATIONS_AND_TROUBLESHOOTING.md` – provoz

# 08 – Communication and Voice

## Rozsah komunikace

> Názvosloví: tento dokument je playbook `WP-08` Communication and Voice. Uživatelský „WP-08 deployment rehearsal“ je samostatný deployment zápis v `PROJECT_STATUS.md` a `07_DEPLOYMENT_AND_ROLLBACK.md`.

- **Hotovo:** textové notifikace v outboxu, doručování přes Discord, P1/P2/P3, dedupe, cooldown, eskalace, retry, ACK a audit.
- **Není hotovo:** TTS/Piper, hlasový výstup, hlasový vstup, obousměrná hlasová komunikace, telefonní hovory.
- **Není hotovo:** jakýkoli hlasový provider, audio zařízení, wake word ani telefonní integrace.

## Notification pipeline

```text
GitHub event / AI analýza / systémová událost
  -> NotificationEngine
  -> priority (P1/P2/P3) + dedupe key + text
  -> notification_events
  -> notification_deliveries (adapter='discord')
  -> Discord runner claim
  -> Discord API POST /channels/{id}/messages
  -> delivery message_id
  -> volitelné !ack / /ack
  -> notification state = acknowledged, audit záznam
```

API proces používá `OutboxOnlyAdapter("discord")`; nemá Discord token. Discord runner je jediný proces, který zná `JARVIS_DISCORD_BOT_TOKEN`.

## Priority a eskalace

| Priorita | Typické použití | Chování |
|---|---|---|
| P1 | AI analýza označená jako critical nebo `requires_human_attention`, eskalovaný incident | Okamžitá notifikace, cooldown se obchází při eskalaci, vyžaduje lidské přezkoumání |
| P2 | Selhání GitHub API/kontextu, nižší závažnost, retryable chyby | Standardní doručení s cooldownem; text výslovně říká, že stav je neznámý |
| P3 | Informační události, úspěšné zpracování, heartbeat | Nejdelší cooldown, nejnižší šum |

- `NotificationReconciliationError` brání tomu, aby nižší priorita potlačila eskalovanou P1 událost.
- API failure notifikace používá stabilní `api_failure_dedupe_key` per installation/repository/event, aby se zabránilo spamu.
- Text API selhání výslovně říká, že stav je neznámý a nebyla provedena žádná automatická oprava.
- Všechny notifikační texty jsou považovány za doporučení pro člověka, ne za pokyn k automatické akci.

## Discord integrace

- Textový bot s přímým HTTPS voláním na `https://discord.com/api/v10`.
- Žádný externí SDK; redirecty zakázány, base URL pinuté.
- `JARVIS_DISCORD_BOT_TOKEN` pouze v env souboru runneru.
- `JARVIS_DISCORD_CHANNEL_ID` určuje jediný povolený kanál.
- `JARVIS_DISCORD_ALLOWED_USER_IDS` omezuje, kdo může poslat `!ack` nebo `/ack`.
- `!ack <id>` a `/ack <id>` přijímají číselné ID doručení, mění stav notifikace a vytvářejí audit.
- Diagnostika stavu bota není dostupná přes příkaz `!status`; používá se systemd a `/health`, `/status`.
- Cursor v `discord_command_state` zabraňuje opakovanému zpracování starých příkazů.
- Claim token a lease zabrání současnému zpracování dvěma runnery.
- Při nedostupné historii se provede `reconcile_unavailable` audit a zpráva může být odeslána znovu; exactly-once není zaručeno.

## Discord zprávy

- Každá zpráva obsahuje prioritu, repository/event kontext, shrnutí, doporučení, čas a lidskou výzvu.
- Footer obsahuje identifikátor doručení použitý pro reconciliation a ACK.
- Délka zprávy je omezena; dlouhé texty se zkracují.
- Chybové hlášky jsou redagovány; token, klíče a citlivé URL se do zprávy nedostanou.

## Budoucí hlasová architektura (návrh, ne implementace)

Pokud bude hlas schválen, návrh počítá s:

1. **TTS/Piper** běžícím lokálně na Pi, bez cloudového TTS.
2. **Audio I/O** odděleným procesem, který konzumuje stejné notifikační události jako Discord.
3. **Hlasovým vstupem** s wake wordem a přísným potvrzováním před jakoukoli akcí.
4. **Obousměrnou komunikací**, kde hlasový asistent může přečíst stav a přijmout ACK, ale nesmí měnit systém bez schválení.
5. **Telefonií** jako volitelným providerem; pouze po samostatném bezpečnostním review a schválení.

Tento návrh nesmí být v dokumentaci ani v odpovědi označen jako hotový. Neexistuje žádný voice modul, dependency ani konfigurace.

## Pracovní balíček WP-08 – Communication and voice

- **Úkoly:** udržovat rozdíl mezi hotovými textovými notifikacemi a navrženým hlasem; prošetřit duplicate Discord risk; připravit lokální TTS specifikaci, ale neimplementovat ji bez schválení.
- **Závislosti:** `WP-02`, `WP-06`; pro implementaci hlasu/telefonie `WP-07`.
- **Požadované změny:** tato dokumentace; budoucí moduly jen po samostatném balíčku.
- **Testy:** notification testy (23), Discord testy (32), GitHub notification integration (8); WP-09 doplnil HTTP request construction testy (`46dd2dc`). Žádné live API volání; pro voice až lokální audio fixture testy.
- **Kritéria dokončení:** textové notifikace zůstávají funkční; voice/phone nejsou označeny jako hotové bez kódu.
- **Blokátory:** chybí TTS dependency, audio stack a telefonní provider.
- **Požadované schválení:** externí hlasové/telefonní služby a jakákoli produkční změna komunikace vyžadují schválení.

# Bambu filamentkatalog

Färgkatalog, prisjämförelse och inköpslista för Bambu Lab-filament, med användarkonton och envägssynk
från användarens Bambu Lab-filamentbibliotek. Körs som en enda Docker-container (Unraid hos ägaren,
nås utifrån via Cloudflare Tunnel). Användaren skriver svenska; allt i gränssnittet, loggar,
commit-meddelanden och svar till användaren är på svenska.

## Arkitektur

- **Bara Python-stdlib** (inga pip-beroenden i runtime). En process: `ThreadingHTTPServer` med
  HTTP/1.1 keep-alive i `katalog/web.py`. Lägg inte till ramverk eller extra processer (nginx togs bort med flit).
- `katalog/web.py` – kärnan: routing (do_GET/do_POST/do_PUT), förfrågningsvalidering (strikt Content-Length, inga Transfer-Encoding,
  16 KB rubriker, 10 s deadline per förfrågan via `_ConnReader`), anslutningsgränser per IP, CSRF, sessioner.
- `katalog/routes/*.py` – sidornas och API:ernas metoder som mixin-klasser per område (account, admin, api, cost, printers,
  prints, shop, spools) som `web.Handler` ärver från. Delade konstanter, gränser och hjälpfunktioner i `katalog/webcommon.py`
  (`from ..webcommon import *`). Nya routes: lägg metoden i rätt modul och kopplingen i `web.py`.
- `katalog/pages.py` – serverrenderade sidor (inloggning, konto, admin, inköpslista). Escapea allt med `e()`.
- `katalog/static.py` – webbappen i minnet (gzip, ETag). `index.html` skrivs om till `app.js?v=<hash>`
  och serveras `no-store`; versionerade filer är `immutable`. Ändrar du `dist/*.js` behövs inget mer.
- `dist/` – katalogdata (`data.json`), webbapp (`index.html`, `app.js`, `prices-ui.js`) och seed `offers.json`.
- `katalog/db.py` – SQLite (DELETE-journal, inte WAL: Unraids FUSE klarar inte WAL). Tabeller:
  users, sessions (bara token-hash), owned, wish, alerts (målpris/rabatt per önskad färg), cart, purchases (+ receipt), prints,
  prefs (budget, low_grams, notify, cost_*, tibber_token), cart_shares (bara token-hash), runs, settings, bambu_links, bambu_pending.
- `katalog/security.py` – scrypt, rate limiters. `katalog/config.py` – alla miljövariabler med säkra standardvärden.
- `katalog/bambu.py` – inofficiellt Bambu-moln-API (inloggning med e-postkod/TFA, filamentbibliotek), matchning
  mot katalogen. Testas mot `tests/fake_bambu.py` via `KATALOG_BAMBU_TEST_BASE`.
- `katalog/scheduler.py` – prisuppdatering 01:00, Bambu-synk var 6:e timme, rensning av sessioner.
- `katalog/cart.py` – inköpslistans planerare: väljer butik per enhet så att totalen inkl. frakt blir lägst
  (girig start + enkelflyttar + samlingsdrag). Fraktregler i `SHOPS`. Mängdrabatter: Bambu Lab EU
  (fasta €-nivåpriser per filamenttyp, `BAMBU_BULK_*`) och procentnivåer per produkt från erbjudandets
  `bulk`/`bulkGroup` (3DVerkstan). Rabatten ska alltid redovisas tydligt i inköpslistan.
  `plan()` har en tidsbudget; `cached_plan()` cachar per användare och räknar om stora listor i en bakgrundstråd
  (även efter varje prisuppdatering). `within_budget()` delar listan i "köp nu" och "kan vänta".
- `katalog/alerts.py` – prisbevakning: samma "lägsta pris"-regel som katalogens JS (`best`), träffar och
  ntfy-aviseringar efter varje prisuppdatering. Bara https till värdar i `config.NOTIFY_HOSTS`, inga omdirigeringar.
- `apply_history()` sätter även `low90` (lägsta på 90 dagar) och `usual` (typiskt pris) per erbjudande.
- `katalog/energy.py` – elpris: elprisetjustnu.se (spot per kvart, utan moms, 404 = ej publicerat) och Tibber GraphQL
  (`total` = energi + skatt + moms, utan nätavgift). Cachas i minnet; testadresser (`KATALOG_ELPRIS_TEST_BASE`,
  `KATALOG_TIBBER_TEST_URL`) godtas bara mot 127.0.0.1. `window_cost()`/`cheapest_start()` räknar över intervallen.
- `katalog/costcalc.py` + `/kostnad` – kostnadsräknaren; `assets/cost.js` läser .gcode.3mf/.gcode i webbläsaren och
  kopplar färger via `/api/match` (samma `bambu.SpoolMatcher` som Bambu-synken). Tibber-token i `prefs` (tibber_token).
- `katalog/printlog.py` + `/utskrifter` – utskriftslogg (tabell prints), import från Bambu-molnet (`bambu.get_tasks`,
  `/v1/user-service/my/tasks`, körs vid varje synk), summor och förbrukningsprognos (`forecast`, även i `/api/owned`).
- `katalog/backup.py` – zip (db via backup-API, state/www/receipts), nattlig kopia i scheduler (`BACKUP_TIME`),
  återställning via `db.restore_from` (bara till kända mappar). Kvitton: `PUT /api/receipt/<köp-id>` (rå kropp,
  typ + magiska byte kontrolleras), `GET /kvitto/<id>` bara för ägaren.
- PWA: `dist/manifest.webmanifest` och `dist/sw.js` (nätet först, cachar bara sida/skript/data.json/offers.json/assets).
  Tibber Pulse: `energy.tibber_live` med minimal WebSocket-klient (`_WS`, bara `*.tibber.com`).
- `katalog/mqtt.py` – minimal MQTT 3.1.1-klient. `katalog/printers.py` – en tråd per skrivare (LAN: port 8883, bblp + åtkomstkod,
  självsignerat cert; moln: `u_<uid>` + Bambu-token mot `us.mqtt.bambulab.com`), slår ihop rapporter, status + AMS + elkostnad.
  Tester mot `tests/fake_mqtt.py` (`KATALOG_MQTT_TEST_PLAIN=1`, `KATALOG_MQTT_TEST_PORT`). LAN-IP måste vara privat.
- `katalog/homeassistant.py` (MQTT-upptäckt, inställt i settings `ha_*`), `katalog/spoolman.py` (bara privata adresser, inga omdirigeringar),
  `katalog/newcolors.py` (Bambu Studios färgtabell, `state/new_colors.json`), `katalog/season.py` (tabell `price_daily`),
  `katalog/groupbuy.py` (samköp, pref `samkop_ok`), `katalog/dataio.py` (export/import utan hemligheter), `katalog/colors.py` (ΔE).
- `katalog/scan.py` + `/lagg-till` (`assets/quickadd.js`, `assets/ean.js`): snabbinmatning för mobilen. `scan.resolve` slår upp
  NFC-tagg (spools.tag), färgnummer, artikelnummer (`prices/bambu_skus.json`) och inlärda streckkoder (tabell scan_codes, per användare);
  `PUT /api/spool` lägger till spolar (valfritt med tagg eller kod att lära in). Bambus RFID är krypterad: spolar kommer i stället från
  AMS:ens `tray_uuid` (lista på /spolar). `assets/nfc.js` skriver spolens adress till egna NFC-taggar (Web NFC, Chrome på Android).
- `katalog/spools.py` (egna spolar, vägning, avdrag från utskrifter, torkstatus), `katalog/materials.py` (riktvärden per typ),
  `katalog/weekly.py` (söndagssammanfattning), underhåll/kamera/utskriftsavisering i `printers.py` (kamera: TLS port 6000, JPEG,
  bara LAN A1/P1). Rabatter per butik: pref `discounts`, `cart.user_offers()`; låst butik per rad: `cart.shop`.
- Integritet: delningssidan visar inget namn, `/logout` skickar `Clear-Site-Data`, API:er utelämnar skrivar-IP, publika
  ntfy-ämnen kräver ≥12 tecken och får ingen `click`-länk, HA/Spoolman kräver privat adress och samtycke (pref `integrations_ok`),
  `/delad/<token>` maskeras i loggen, neutrala felsidor (`error_message_format`).
- Personliga API-nycklar (`api_tokens`, bara hash, prefix `kat_`) gäller bara `/api/v1/*` och `/api/printers` via `api_user()`.
- Tabeller även: printers, projects, api_tokens, price_daily, scan_codes; spools har `tag`; prints har `reason` och `project_id`.
- `katalog/history.py` – prishistorik per färg för diagrammet (`/api/history`), läser `state/price_history.json`.
- `/delad/<token>` visar en inköpslista utan inloggning (skrivskyddad). Serverrenderade sidor får bara skript
  från `/assets/` (t.ex. `print.js`), aldrig inline.

## Prishämtning (`katalog/prices/`)

En modul per källa med `run(http, matcher, state, log, now) -> [offer]`, registrerad i `update.py:SOURCES`
och i `config.PRICE_SOURCES`. Alla anrop går via `common.Http` som bara tillåter värdar i
`common.ALLOWED_HOSTS` (lägg till nya butiker där) och följer bara omdirigeringar inom listan.

| Källa | Modul | Hur |
|---|---|---|
| 3DJake | `jake.py` | JSON-LD per variant (`sai`), hittar syskonfärger via länkar |
| 3D Prima | `prima.py` | kända produktsidor (seed_state), JSON-LD med listpris |
| Tradera | `tradera.py` | Next.js flight-data (`self.__next_f.push`), annonssidor |
| Bambu Lab EU | `bambustore.py` | produktsidornas JSON-LD ProductGroup; EUR→SEK via ECB. `/products.json` är avstängt hos Bambu |
| 3DVerkstan | `verkstan.py` | WooCommerce Store API + `data-product_variations`; priser **exkl. moms** (×1,25); färg via Bambus artikelnummer (`bambu_skus.json`) |
| 3DExperten | `experten.py` | Shopify `products.json` (samlingar med "bambu"); svenska färgnamn översätts; hela färgnamnet måste stämma |

Erbjudandeformat: `key` (`"<typ>|<färgkod>"`), `shop`, `title`, `url`, `price` (kr inkl. moms), `listPrice`,
`shipping`, `fee`, `weight` (g), `pack` (`Spole`/`Refill`), `kind` (`fixed`), `condition`, `endAt`,
`shippingNote`, `sourceNote`, `checkedAt`, valfritt `fx`, `bulk`, `bulkGroup`.
Hellre hoppa över en vara än matcha fel färg. En källa som fallerar eller plötsligt ger 0 behåller sina
tidigare priser. `apply_history()` räknar ordinarie pris (butikens listpris, annars 30-dagarsmedian) och rabatt.

Undersökta butiker som inte är källor (probe, november 2026): Webhallen (API:t
`/api/productdiscovery/search/<sökord>` går att läsa, men 0 träffar på "bambu lab"; filament från PrimaValue/Flashforge),
Kjell & Company (märkessidan Bambu Lab har bara skrivare och reservdelar, filamentkategorin bara Addnorth/Copymaster3D),
NetOnNet (inget Bambu-filament). Inet, Proshop, Elgiganten och Dustin svarar med bot-skydd (Cloudflare-/Vercel-utmaning
eller 403) och Komplett svarar inte från GitHubs servrar – de kringgås inte.

## Kommandon

```bash
python3 -m unittest discover -s tests -p 'test_*.py'      # enhetstester (snabba, kör alltid)
KATALOG_DATA_DIR=/tmp/kd KATALOG_SEED_DIR=dist python3 -m katalog serve   # lokal server
python3 tests/integration.py http://127.0.0.1:8080         # integrationstest mot körande server
python3 -m katalog update --sources 3dverkstan,3dexperten  # prishämtning (kräver nätåtkomst till butikerna)
```

Döda bara egna serverprocesser med `pkill -f '^python3 -m katalog'` (inte `pkill -f katalog`).

## CI, publicering och drift

- `.github/workflows/ci.yml`: enhetstester, integrationstest, soak-test, Unraid-simulering (macvlan),
  publicerar `ghcr.io/braxhn/bambu-filamentkatalog:latest` (amd64+arm64) från `main`.
  Användaren uppdaterar med **Force update** i Unraid; påminn om det efter ändringar.
- Prishämtningen körs bara i containern (ingen schemalagd hämtning i GitHub Actions; den togs bort eftersom
  butiker som Tradera och Bambu Lab EU blockerar GitHubs servrar). `katalog/sourcewatch.py` aviserar administratörer
  (ntfy + Home Assistant) när en källa misslyckats två körningar i rad, och när den fungerar igen.
- Container: `python:3.13-alpine` + tini + su-exec, startar som root bara för att chowna `/data` till
  PUID:PGID (99:100), kör sedan som den användaren. Read-only rotfilsystem, `--cap-drop ALL` +
  CHOWN/SETUID/SETGID/DAC_OVERRIDE. Unraid-mall i `unraid/`.
- Om sandlådan inte når en butik: grenen `probe` har ett arbetsflöde som hämtar sidor och pushar
  resultatet till grenen `probe-results` (klona den för att läsa). Annoteringar läses med
  `gh api repos/.../check-runs/<job-id>/annotations` eftersom loggar/artefakter kan vara blockerade.

## Säkerhet (behåll)

Appen exponeras mot internet. Behåll: scrypt, sessionstoken bara som hash, CSRF (token + Origin),
inloggningsgränser per IP och konto+IP (fördröjning, inget globalt lås), identiska svar vid fel
användarnamn/lösenord, `TRUSTED_PROXIES` (standard loopback), `ALLOWED_HOSTS`, host-allowlist för
skrapare, escaping i både server- och klientkod (`esc`, `safeUrl`, `hexOk` i JS).
`/healthz` och loopback undantas från `ALLOWED_HOSTS` (healthcheck).

## Konventioner

- Uppdatera README.md (svenska) när beteende eller miljövariabler ändras.
- Lägg till/uppdatera tester i `tests/` för ny logik; syntetiska fixtures, inga nätanrop i enhetstester.
- Sidfoten ska innehålla "Created by Helicon & BraXhn".

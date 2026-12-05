# Datasets

## 1. Punkty schronienia w Polsce (PSP refuge points)

| | |
|---|---|
| Publisher | Komenda Główna Państwowej Straży Pożarnej (KG PSP) |
| Catalogue | dane.gov.pl, dataset 28058 — https://api.dane.gov.pl/1.4/datasets/28058 |
| Live file | https://gdziesieukryc.pl/PS_XML/punkty_schronienia.csv (harvester description: `…/punkty_schronienia.xml`) |
| Licence | CC BY 4.0 (attribution: "Dane: Komenda Główna PSP, gdziesieukryc.pl") |
| Update frequency | weekly (per the catalogue) |
| Format | CSV, UTF-8 with BOM, comma separator, RFC 4180 quoting, 11 columns |
| Columns used | `Identyfikator publiczny` (stable key, `OZO-` + 12 hex), `Gmina`, `Powiat`, `Wojewodztwo`, `Szerokosc geograficzna`, `Dlugosc geograficzna`, `Adres`, `Dostepnosc` |
| Availability values | `Całodobowa` (24 h), `Określone godziny` (set hours), `Na żądanie` (access through mutual help, not guaranteed) |

**What the data does not contain:** capacity, protection level, technical condition, occupancy. Łącznik
therefore asks the shelter manager for capacity when a point is activated as a site, and occupancy comes only
from our own reports (`occupancy_reports`). The UI labels "Na żądanie" as not guaranteed.

### Offline snapshot in this repository

`data/shelters/psp_snapshot.csv.gz` (2.6 MB) holds **87,806 points, PSP data as of 2026-10-24**, so the map and
the shelter search work without Internet from the first start.

How it was made: the build environment could not reach `gdziesieukryc.pl` directly, so the snapshot was taken
from the compact copy published in the public repository `gryczanm/schron-app` (`public/dane/punkty.json`,
generated from the official CSV, data date 2026-10-24). That copy keeps id, coordinates, address, municipality
and availability but not the county and voivodeship columns. For the snapshot only, the voivodeship was derived
from the coordinates with the Natural Earth outlines below (point-in-polygon). It is **approximate**: 129 points
fall outside every outline (coast, borders), and a few hundred points near voivodeship borders can be assigned to
the neighbouring voivodeship because the outlines are simplified. Per-voivodeship counts differ from the official
ones by up to about ±400 (largest differences: podlaskie / warmińsko-mazurskie).

**Use the official file when online:** `python -m lacznik shelters fetch` (or *Settings → Download current PSP
data*) downloads the CSV from gdziesieukryc.pl and replaces the snapshot with the exact official columns.
Points already used as project sites are never deleted on refresh.

Observation from the data (for the pitch): in the bounding box 52.1–52.37 N, 20.85–21.27 E (Warsaw area) there are
7,875 points, of which **111 (1.4%) are available 24 h**; in the Mokotów demo area (52.17–52.22 N, 21.00–21.07 E)
only 2 of 777. Measured on the snapshot with the queries in `lacznik/services/shelters.py`.

## 2. Voivodeship outlines (offline background map)

| | |
|---|---|
| Source | Natural Earth, Admin 1 – States, Provinces, 1:10m (`ne_10m_admin_1_states_provinces.geojson`, GitHub `nvkelso/natural-earth-vector`) |
| Licence | Public domain |
| Processing | 16 Polish voivodeships (`iso_a2 = PL`), Douglas–Peucker simplification (tolerance 0.004°), coordinates rounded to 4 decimals, Polish names → `lacznik/assets/poland_voivodeships.geojson` (44 KB) |

When the laptop is online the map also shows OpenStreetMap tiles (© OpenStreetMap contributors). The public
OSM tile servers do not permit offline use or prefetching, so no tiles are cached; see FUTURE.md for self-hosted
offline tiles.

## 3. Demo scenario data (synthetic)

`lacznik/seed.py` creates a fictional winter-blackout operation in Warsaw-Mokotów: 24 people (all names, phone
numbers, e-mails, addresses and health data are invented; e-mails use the reserved `example.org` domain), 3
organizations, 3 clusters, 5 teams, 10 skills, 10 supply items, 2 warehouses, stock lots, assets, trainings,
certificates, shifts, work sessions and about 90 log entries. Two real PSP refuge points near Mokotów are
activated as sites. Times are relative to the moment of `setup`/`reset`, so the scenario is always current.
The scenario is built to contain specific situations (fatigue-limit violations, a critical water forecast, an
expiring lot, a low generator, urgent unassigned tasks, a certificate to verify); they are listed at the top of
`seed.py`. Organizations and buildings marked "(demo)" are fictional.

## 4. Parameters taken from published standards

| Parameter | Value | Reference |
|---|---|---|
| Drinking water in the forecast | 3 L per person per day (`items.per_person_day`) | Sphere Handbook, water supply standard: survival intake (drinking and food) 2.5–3 L/day; average total use at least 15 L/person/day. Our 3 L covers drinking only, which is what shelters hand out; change it per item. |
| Food | 1 ration per person per day | one ration = one person-day (demo convention) |
| Fatigue limits (defaults) | 12 h work in any 24 h; 8 h without a 1 h break; red zone ≥ 80 | Inspired by EU Working Time Directive 2003/88/EC (11 consecutive hours of daily rest per 24 h, a break when the working day exceeds 6 h). The directive covers workers, not volunteers; these are tunable defaults, not legal limits. |

## 5. Datasets suggested by the organizers

Not used in this version: the system's AI works on its own operational database (structured records and the log),
not on a medical knowledge base. `FUTURE.md` lists how the first-aid datasets could feed a procedures agent.

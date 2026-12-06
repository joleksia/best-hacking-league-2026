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

`v2/shelters_poland.csv.gz` (3.0 MB) holds **87,806 points, PSP data as of 2026-10-24**, so the map and the
assistant's shelter facts work without Internet from the first start. It is loaded once into an empty database
(about 0.4 s; an older database that held only the 302 Warsaw points gets the missing ones added). The map asks for
the points in its viewport only: grid clusters when zoomed out, single points from zoom 12. The assistant's
snapshot lists, for every active project with coordinates, the three nearest points open 24 h within 30 km.
`v2/shelters_warsaw.csv` (302 points in gmina Warszawa, same snapshot) is the fallback and the tests' file.

How it was made: the build environment could not reach `gdziesieukryc.pl` directly, so the snapshot was taken
from the compact copy published in the public repository `gryczanm/schron-app` (`public/dane/punkty.json`,
generated from the official CSV, data date 2026-10-24). That copy keeps id, coordinates, address, municipality
and availability but not the county and voivodeship columns. For the snapshot only, the voivodeship was derived
from the coordinates with the Natural Earth outlines below (point-in-polygon). It is **approximate**: 129 points
fall outside every outline (coast, borders), and a few hundred points near voivodeship borders can be assigned to
the neighbouring voivodeship because the outlines are simplified. v2 shows and uses only id, coordinates,
address and availability.

Counts in the snapshot: 19,579 points open 24 h (`Całodobowa`), 7,565 with set hours, 60,662 on request.
Observation for the pitch: in the bounding box 52.1–52.37 N, 20.85–21.27 E (Warsaw area) there are 7,875 points,
of which **111 (1.4%) are available 24 h**.

**Refreshing:** download the official CSV from the live file above and rebuild the snapshot; v2 has no automatic
download (v1's `shelters fetch` is in tag `v1-final`).

## 2. Voivodeship outlines (offline background map)

| | |
|---|---|
| Source | Natural Earth, Admin 1 – States, Provinces, 1:10m (`ne_10m_admin_1_states_provinces.geojson`, GitHub `nvkelso/natural-earth-vector`) |
| Licence | Public domain |
| Processing | 16 Polish voivodeships (`iso_a2 = PL`), Douglas–Peucker simplification (tolerance 0.004°), coordinates rounded to 4 decimals, Polish names → `v2/assets/poland_voivodeships.geojson` (44 KB), drawn under the dashboard map |

When the laptop is online the map also shows OpenStreetMap tiles (© OpenStreetMap contributors). The public
OSM tile servers do not permit offline use or prefetching, so no tiles are cached; offline, the voivodeship
outlines are the background.

## 3. Demo scenario data (synthetic)

`v2/seed.py` creates a fictional flood operation in Nysa (opolskie): 15 people (2 supervisors, 13 volunteers; all
names, phone numbers and health data are invented), 2 warehouses, a school used as a shelter, supply items with
minimum levels, tasks with and without time estimates, victims and a closed exercise project. Times are relative to
the moment of `make reset`, so the scenario is always current. It is built so every branch of the decision tree has
something to do (one volunteer over 100 % fatigue, an overdue job, water below its minimum, a missing person); the
list is at the top of `seed.py`.

## 4. Parameters taken from published standards

| Parameter | Value | Reference |
|---|---|---|
| Fatigue limits (defaults) | 12 h work in any 24 h; 8 h without a 1 h break; warn / no new assignment / release at 80 / 90 / 100 % (presets per incident type in `v2/docs/TREE.md`) | Inspired by EU Working Time Directive 2003/88/EC (11 consecutive hours of daily rest per 24 h, a break when the working day exceeds 6 h). The directive covers workers, not volunteers; these are tunable defaults, not legal limits. |

## 5. Datasets suggested by the organizers

Not used in this version: the system's AI works on its own operational database (structured records and the log),
not on a medical knowledge base.

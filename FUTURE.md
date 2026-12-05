# Future plans and features

Ideas we deliberately left out of the MVP, roughly in priority order.

## 1. Communication input channels (deferred decision)

Today the communication log is filled by hand (radio, phone, in person, message, note) and agents read it. Next:

- **Radio / message log import**: paste or upload a radio log or form export; a *comms agent* extracts location,
  hazard, number of people and needs, quotes the exact span for every extracted field (code checks the quote exists),
  de-duplicates repeated reports, flags contradictions and "silent sectors", and proposes tasks — the ŁĄCZNIK pipeline
  from our earlier plan, plugged in as a fifth agent.
- **Voice notes offline**: whisper.cpp speech-to-text on the laptop; keep the raw audio next to the transcript.
- **SMS gateway**: an Android phone as a local SMS gateway for volunteers without the app.
- **Off-grid mesh**: Meshtastic / LoRa nodes for short status messages between sites when mobile networks are down.
- **E-mail / form ingest** when the Internet is available.

## 2. Maps and navigation offline

- Self-hosted vector tiles for Poland (e.g. a PMTiles extract served by the laptop); the public OSM tile servers do
  not permit offline use.
- Offline routing to shelters and between sites (OSRM or GraphHopper with a Poland extract).
- Daily conditional refresh of the PSP file (ETag / If-Modified-Since), flagging duplicates and outlier coordinates.

## 3. Security for real deployments

- HTTPS on the LAN with a local CA; CSRF tokens; session expiry and PIN rotation; per-site access rules.
- Encryption at rest for personal data (e.g. SQLCipher); read-audit for special-category data.
- Signed, write-once export of the hash-chained log to an external medium.

## 4. Multi-device and multi-site

- Sync between several laptops (replicated SQLite or CRDT-based records) with conflict review.
- Progressive web app with local push notifications and an offline queue on phones.
- QR/barcode scanning of stock lots and assets on phones.

## 5. AI

- Evaluation harness: 30–50 scripted crisis scenarios, measuring proposal correctness, verifier agreement, false
  blocks and latency per model (cloud vs local); publish the numbers in the docs.
- Polish-first local models (e.g. Bielik) benchmarked against Qwen / Llama for tool calling.
- MCP server exposing the read tools to other agents (`acp.json` custom MCP), so other IDE agents can query the
  situation picture.
- Procedures agent on a local first-aid / civil-protection knowledge base (RAG with file + section citations), e.g.
  from the organizers' suggested datasets after a quality check.
- Shift optimisation over a whole night (assignment solver, e.g. OR-Tools) instead of one-shift-at-a-time ranking.
- Ability to gather info about nearby shelter sites and info like: capacities
-  Ability to best guess based on available information and type of situation Supply needs if not provided even after prompting.
- Ability to add projects which will be the same as incidents.

## 6. Product

- Availability calendar for volunteers; family / dependants info; vulnerable-person registry per site with consent.
- Supplier and donation intake; distribution lists per family.
- Accessibility review (screen readers, high-contrast mode) and full Ukrainian/Russian review by native speakers.

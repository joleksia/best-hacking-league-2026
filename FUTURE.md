# Future plans and features

Ideas we deliberately left out of the MVP, roughly in priority order.

## 0. Team decisions and to-do (5 Dec 2026)

Done (in the code, with tests):

- [x] **Situation and incident merged**: every incident is its own project ("situation" is only that incident's
      status). The AI opens a new incident in one step (`open_incident`: project, supervisors, incident task, supply
      task, volunteer call-out); the same incident reported twice is blocked as a duplicate.
- [x] **Two roles only**: Supervisor (full access) and Volunteer; older databases are migrated automatically.
- [x] **Several supervisors per incident, several incidents per supervisor**; alerts go to the incident's supervisors.
- [x] **Approvals**: one plan per request (approve selected / reject the plan).
- [x] **Autopilot is the default**, with a one-click switch to manual in the header; it covers every active incident
      and does not stall when the verifier is unreachable (code rules decide, marked "guard only").
- [x] **Volunteers don't need the portal**: the schedule counts as hours worked; check-in is optional.
- [x] **Staffing decision tree** in code and in [docs/DECISION_TREE.md](docs/DECISION_TREE.md): relieve + replacement
      in one action, swap before a limit is broken, rest rule (8 h after ≥ 6 h of duty), fill short shifts, ask the
      incident's supervisors for more volunteers with the reasons.
- [x] **One verifier** (verifier 2 retired); AI decision log under *Settings*.
- [x] **Supervisors can do almost everything through the assistant** (onboarding, records, logistics facts), on
      their behalf and never from the autopilot; tools reference generated in [docs/AI_TOOLS.md](docs/AI_TOOLS.md).
- [x] **Assistant on every screen**: ✦ button bottom-right (Ctrl+K) opens a floating chat bar.
- [x] **Offline mode**: local Qwen3 8B on Ollama (reader and verifier) before the parser; diagrams in
      [docs/AI_MODES.md](docs/AI_MODES.md).
- [x] **New AI architecture (6 Dec): "the model reads, code decides"** — one structured-output call per message
      (names, no ids), entity resolution (Polish inflection, Cyrillic, aliases; ambiguity → a question), decision
      models (constraints → score → Hungarian), plans with dependencies, verifier checks the reading, policy as a
      decision table, model-free autopilot, grounded answers to questions. Replaces the router + tool-calling agents
      (which invented ids and could not chain steps). [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), pitch:
      [docs/PITCH.md](docs/PITCH.md).
- [x] **Chat memory**: the last turns (asked, understood, done, questions) go to the reader.
- [x] **Speech to text**: cloud (Gemini 3.1 Flash Lite, OpenRouter) → local whisper small → voice note in the log.
- [x] **MCP server** (`python -m lacznik mcp`) with the same checked actions; **models**: GLM-5.2 from Z.ai for
      reading and reports, Qwen3.8-27B on OpenRouter as the verifier.
- [x] **Skill catalog**: digging is its own skill (it was part of "sandbags"); a supervisor can add skills by chat;
      trainings may have no skill.

Still to decide or build:

- [ ] **Communication log**: keep manual entry (radio, phone, note) for the demo; importing radio logs/voice is §1.
- [ ] **Local verifier of another family**: offline, reader and verifier are the same Qwen3 8B; add e.g. a Gemma or
      Llama model as the local verifier when the laptop has the memory.
- [ ] **CP-SAT (OR-Tools) for multi-day rosters**: the Hungarian assignment fills places now; a week's roster with
      combined rules (rest, fairness, preferences) needs a constraint solver behind the same `decide.py` interface.
- [x] **Approve by chat**: "tak" / "nie" answers what the chat just suggested; cards approve in place.
- [x] **A supervisor's own command runs at once**; the AI's choices (e.g. who fills the freed place, with priorities)
      are asked as follow-ups.
- [ ] **Decision making, next round**: stronger, defendable models (see the team's notes) — e.g. explicit utility
      weights per incident type, CP-SAT rosters, sensitivity analysis shown with each choice.
- [ ] **Learned weights**: tune the score weights (skill 40, rest 30, load 15, language 10, team 5) from supervisors'
      overrides, still as a transparent formula.
- [ ] **Actions and models for them**: decide per incident type which of the 35 AI actions may run on autopilot
      (today: risk level decides; on-behalf actions only on a supervisor's request).
- [ ] **Fatigue from health, age and condition**, without exposing medical data: a supervisor sets a "limited duty"
      factor k per person (e.g. k = 0.75 → 9 h per 24 h, 6 h continuous):
      `fatigue = 100 · min(1, max(h24/(12k), continuous/(8k), (self−1)/4))`. Age is not stored today.
- [ ] **Security: never show the system prompt** — a rule in the prompts plus an output check that blocks replies
      quoting them.
- [ ] **Report**: a Polish/English choice when exporting (today: the user's interface language); a 2–3 line headline
      summary before the cited sentences.
- [ ] **System prompt**: answer with a short summary first, in simpler words.
- [ ] **Dispatch board**: one screen showing who is where now and who goes next (the decision tree already fills
      shifts; this is the view for the supervisor).
- [ ] *(unclear item "in the approvals" from the list: to clarify)*

Suggestions that follow from the above:

- **Supervisor actions on behalf of volunteers without phones**: mark a no-show, a break "until 14:00", or "went
  home" in two taps; the decision tree refills the gap at once.
- **Rotating breaks**: when coverage allows, propose a 30–60 min break for anyone past 4–5 h continuous work, before
  the 8 h limit is near.
- **Supervisor fatigue**: supervisors also get tired; show their hours and suggest a handover to the incident's
  other supervisor.
- **Incident lifecycle**: close an incident (with a final report), and merge two projects that turn out to be the
  same incident.
- **Incident location on the map**: store coordinates when an incident is opened and suggest the nearest PSP points.
- **Z.ai rate limits**: run the verifier after the planner instead of in parallel when the provider returns 429.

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

## 6. Product

- Availability calendar for volunteers; family / dependants info; vulnerable-person registry per site with consent.
- Supplier and donation intake; distribution lists per family.
- Accessibility review (screen readers, high-contrast mode) and full Ukrainian/Russian review by native speakers.
- **Turkish interface** (`tr`): add a fifth column to every translation tuple in `i18n.py` / `i18n_ui.py`, the
  language picker and agent answers. Mind Turkish casing (dotted İ/i and dotless I/ı): don't rely on `str.lower()`
  / `str.upper()` for comparisons of Turkish text.
- Ability to gather info about nearby shelter sites and info like: capacities
-  Ability to best guess based on available information and type of situation Supply needs if not provided even after prompting.
- Ability to add projects which will be the same as incidents. *(done 5 Dec: incidents are projects, see §0)*

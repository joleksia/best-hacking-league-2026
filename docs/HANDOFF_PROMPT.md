# Handoff prompt: continue building Łącznik (BHL 2026, AI challenge)

> Paste everything below the line into a new agent session and attach the repository
> (`https://github.com/joleksia/best-hacking-league-2026`, branch `master`, or the team's local folder).
> State as of Sunday 6 Dec 2026, ~01:30 CET (after the "model reads, code decides" rebuild).

---

## 0. Your role and hard rules

You are a senior Python engineer taking over a working hackathon MVP. The team is out of time and tokens: work
carefully, verify everything, and never break what works. The user's words were "make no mistakes".

Rules you must follow:

1. **Do not sign commits as Claude or an AI.** No `Co-Authored-By`, no "Generated with" lines. Commit as the repo
   owner's identity (`Jakub Oleksiak`), with plain messages.
2. **Never print, log, copy or commit API keys.** `.env` holds `ZAI_API_KEY` (and maybe `OPENROUTER_API_KEY`). When
   you must look at `.env`, mask values (`sed -E 's/(KEY=).*/\1***/'`). Remote file tools may refuse to write `.env`:
   then tell the user the exact lines to change by hand.
3. **Keep all 80 tests green** (`pytest`) and `pyflakes lacznik tests` clean after every change. Add tests for every new
   behaviour (the suite uses a scripted fake model, `tests/conftest.py::FakeLLM`).
4. **Python 3.11+** (FastAPI 0.165.2 requires it). Pinned versions are in `requirements.txt`; don't bump without need.
5. **Offline first.** Every feature must work in rule mode (no model reachable). Cloud models are optional.
6. **Four languages** for every UI string: Polish (primary), English, Ukrainian, Russian, as 4-tuples in
   `lacznik/i18n_ui.py` (UI) or `lacznik/i18n.py` (log/outcome text). A test fails on untranslated template text.
7. **Agents propose, code decides, humans approve.** Never let a model write to the database directly; every write
   goes through a proposal → guard → verifier → policy (see §5).
8. Read before you edit; match the existing style (small functions, services raise `ServiceError` with translated
   messages, app-side timestamps via `db.ts()`, hash-chained log via `logbook.add`).
9. Ask the user only when a choice is theirs and costly to undo. Otherwise pick the sensible default and say so.
10. Physical facts (delivery done, fuel added, person checked out) are recorded by humans only; skills, certificate
    verification and training results are granted by human supervisors only.

## 1. Hackathon context

- **Event:** Best Hacking League 2026 (BEST Warsaw), AI challenge "Lokalni agenci: Modele Odporne na Kryzys"
  (JetBrains). Team **The Beatles** (42warsaw), 3 people. Pitch in **Polish**.
- **Official task (Zadanie-AI.pdf):** a working prototype of a local AI agent or simple multi-agent system,
  autonomous on an edge device (laptop) without Internet; local LLM (Ollama, LM Studio, llama.cpp); more than chat:
  tool calling on local data / multi-step reasoning; **agent core speaks ACP (Agent Client Protocol) over stdio with
  `~/.jetbrains/acp.json`, runnable and testable in a JetBrains IDE (Air plugin)**. Own UI allowed if it uses the same
  engine/DB. External (cloud) solutions allowed for hardware reasons if the design would run locally with budget;
  say so in the pitch. Documentation must name the datasets.
- **Judging:** 30% creativity (tools, MCP, multi-step reasoning, anti-hallucination) · 20% fit to theme (no network,
  information chaos, time pressure, full offline) · 20% practical use (reliability, speed on limited hardware) ·
  20% design and ease of use (clear answers, readable citations, IDE comfort) · 10% completeness (ACP stdio +
  acp.json in Air, clean extensible architecture).
- **Deadlines:** Sun 6 Dec **11:45** slides by e-mail; **12:00** work ends (everything committed and pushed);
  12:00–13:00 pre-eliminations (presentation + code); 13:30 finals (5 min pitch + 3 min Q&A).

## 2. What the team asked for (original requirements, condensed)

An AI-powered, simplified rebuild of **Sahana Eden** (disaster-management platform), built fresh in Python:

- Multi-agent: one main model plus multiple verifier models checking each other's work.
- Runs on a cloud API now (**Z.ai GLM** and **OpenRouter**), but must keep working if the API is swapped for a local
  model API (hardware not available yet). Offline operation.
- **Map** with a selector of official shelters/refuge points (PSP data, "gdziesieukryc.pl", all of Poland): attach a
  shelter to a project, assign a team and stock, record occupancy.
- **Project report export: PDF + CSV** with communication logs, task logs, status updates, resource status, and an
  **AI summary citing log entry IDs**.
- Modules: Organization, Staff, Volunteers, Teams/Clusters, Projects, Assets (Inventory, Stock, Warehouses).
- People: skills, certificates (staff validate), trainings (staff create; passing grants the skill), personal info
  (emergency contact, full name, address, phone, driving licence, blood type, allergies, languages).
- Volunteers: availability, hours worked, fatigue; they don't manage others. **Smart fatigue-based shift warnings
  and dynamic re-arrangement.**
- Logistics: transfers, reservations, expiry dates, consumption forecasts, prioritisation of people and supplies.
- Languages PL/EN/UK/RU. Primary user: **shelter manager**. Roles Admin/Staff/Volunteer with a role switcher.
- One laptop as server; phones join over local Wi-Fi.
- Autonomy: read status of staff/volunteers, assign tasks, notify staff, summarise and report.
- Communication input channels (radio, SMS…) deferred to `FUTURE.md`.

**Changed by the team later on 5 Dec (already implemented):** only two roles, **Supervisor** (full access) and
**Volunteer** (admin → supervisor, staff removed); every incident is its own project, created by the AI; several
supervisors per project and several projects per supervisor; **autopilot is the default** with a one-click switch
to manual; volunteers must not need the portal (the schedule counts as worked time); a staffing decision tree in
code and docs; **only one verifier** (verifier 2 retired); the AI decision log lives under Settings. The team's open
to-do list is `FUTURE.md` §0.

Decisions already taken: cluster = functional sector (UN cluster idea) containing teams with leaders; project = one
operation, open-ended, phases recorded as status updates; seeded scenario = winter blackout in Warsaw-Mokotów;
hero moment = cut the cloud on stage and the system keeps working in rule mode, a phone on local Wi-Fi gets the
notification, the PDF has a cited AI summary, the hash-chained log detects tampering.

## 3. The product: Łącznik

FastAPI + Jinja2 server-rendered web app + vanilla JS, SQLite (WAL), Leaflet 1.9.4 (vendored), fpdf2 PDFs with
DejaVu fonts, segno QR codes, httpx, official `agent-client-protocol` SDK 1.1.0 for the IDE agent.

Run:

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                     # add keys
python -m lacznik setup                                  # DB + 87,806 PSP points + demo scenario
python -m lacznik serve                                  # prints laptop + LAN addresses (QR on dashboard)
python -m lacznik doctor                                 # one tiny tool-calling request per configured model
python -m lacznik install-acp                            # registers "Lacznik" in ~/.jetbrains/acp.json
```

Other commands: `reset` (fresh demo relative to now), `shelters fetch` (official PSP CSV when online), `backup`,
`verify` (log hash chain), `tamper` (demo: corrupt an entry), `acp` (stdio agent).

Demo accounts (PIN **1234**): supervisors Ewa Zielińska, Tomasz Wójcik (shelter manager, shelter A), Agnieszka
Lewandowska, Piotr Kamiński (logistics), Maria Dąbrowska (medical), Oksana Melnyk; volunteers Anna Kowalska,
Ołeh Kowalenko, Kacper Mazur, Zofia Krawczyk, Michał Piotrowski, Natalia Grabowska, Jan Pawlak.

Seeded problems the agents/autopilot should find: Anna would break the 24 h limit on tonight's medical shift
(Ołeh is a rested, first-aid, Ukrainian-speaking replacement); generator operator Michał would exceed continuous
hours; drinking water at shelter A under 12 h with no reservation; infant formula expiring in 4 days and an expired
ration lot; generator under 6 h of fuel; urgent unassigned water-delivery task; pending first-aid certificate;
first-aid training tomorrow.

## 4. Repository map

```
lacznik/
  __main__.py        CLI (setup, reset, serve, acp, mcp, install-acp, doctor, shelters, backup, verify, tamper, tools-doc)
  config.py          paths, .env loader (existing env vars win), limits: MAX_HOURS_24H, MAX_CONTINUOUS_H,
                     FATIGUE_RED, STOCK_CRITICAL_H, LLM_TIMEOUT_S, MAX_PROPOSALS_PER_RUN=20 (steps per request)
  db.py              SQLite helpers, tx() = BEGIN IMMEDIATE, frozen_time for seeding, init_db runs schema.sql
                     (CREATE IF NOT EXISTS, so new tables appear in old DBs at startup; new COLUMNS need a migration)
  schema.sql         all tables (organizations, clusters, teams, people, skills, certificates, trainings, shifts,
                     shift_assignments, projects, tasks, sites, shelters, warehouses, items, lots, reservations,
                     assets, log, notifications, proposals, ai_runs, ai_steps, reports, sessions, chat_messages…)
  logbook.py         hash-chained "black box" log (SHA-256, prev_hash), verify_chain()
  seed.py            demo scenario (events executed through services with frozen clocks)
  i18n.py, i18n_ui.py  translations (4-tuples pl, en, uk, ru); t(key, lang, **kw)
  services/          business rules, no AI: incidents (open_incident: project + supervisors + tasks + call-out), people (skills, certs, trainings), fatigue (score, eligibility,
                     candidates, call_out), inventory (FEFO lots, reservations, transfers, forecast, expiry,
                     assets/generators), projects (projects, tasks, priority, sites, occupancy), shelters (PSP data),
                     reports (PDF/CSV), situation (alerts), notify
  ai/                "the model reads, code decides" (docs/ARCHITECTURE.md)
    pipeline.py      orchestrator run(): understand → ask | resolve → decide → plan → guard/verifier/policy → act
                     → explain; chat memory (session_ctx:<session> setting, last 4 turns)
    understand.py    ONE structured-output LLM call → Intent {language, kind act/ask/chat, actions[{action, args
                     with NAMES}], ask{topics, about}, reply}; validate() against the catalog; with_parser() = no model
    intents.py       action catalog derived from the tool registry: id params → name slots, DECIDABLE slots (*),
                     macros fill_shifts / staffing_review / supply_review; known_records() = labels the model copies
    resolve.py       names → records: fold (diacritics, Cyrillic, w→v), Polish inflection, aliases, ids only if
                     the label agrees, pending records of earlier plan steps → {"$ref": step}
    decide.py        decision models: hungarian(), best_for_shift/task, shift_of, fill_shifts (Hungarian),
                     supply_need, best_warehouse; every Choice has why/alternatives/excluded
    plan.py          Builder: resolve slots, decide empty ones, link refs, fold grant_skill into create_person,
                     reasons by code, issues (ambiguous / not_found / missing / gap / no_choice)
    answer.py        questions: topics → read tools run by code → model phrases the facts (fallback: rules)
    proposals.py     lifecycle, guard, DECISION_TABLE / decide_explained, plan dependencies (refs, substitute,
                     dr_waits_for_step, dr_step_failed), execute, approve/reject, plans
    verify.py        verifier_1: does each step match the request + facts? strict JSON verdicts
    tools.py, tools_admin.py  22 read + 36 write tools (20 'on behalf'); tools_doc.py writes docs/AI_TOOLS.md
    rules.py         staffing decision tree (fill via Hungarian) + supplies + urgent tasks + rule-mode answer
    autopilot.py     alerts → notifications → decision models (no LLM) → verifier if reachable → policy
    trace.py         decision trace (understand, resolve, decide, plan, lookup, proposal, verify, decision, answer)
    llm.py           OpenAI-compatible client, failover chains, thinking control, doctor()
    reporter.py      report summary with [#id] citations, code checks, verifier check, deterministic fallback
    agents.py        compatibility shim (old import path) → pipeline
  services/speech.py speech to text: cloud (OpenRouter Gemini 3.1 Flash Lite, input_audio) → local whisper
                     (faster-whisper / openai-whisper / whisper.cpp / OpenAI-style) → voice note in the log
  mcp_server.py      MCP stdio server (hand-written JSON-RPC): ask, read tools, act_<action> with name slots
  acp_agent.py       ACP stdio agent (plan streaming, tool calls, session/request_permission, slash commands)
  web/app.py         ~95 routes; templates/ (base, dashboard, me, assistant, map, projects, project, shifts,
                     people, person, person_form, org, trainings, training, logistics, approvals, ai_runs,
                     ai_run, log, notifications, settings, login, macros); static/css/app.css, static/js/*.js
data/shelters/psp_snapshot.csv.gz   87,806 PSP refuge points, data date 2026-10-24 (offline copy)
docs/  ARCHITECTURE.md (formulas, AI pipeline, policy table), AI_MODES.md (mode + speech diagrams), AI_TOOLS.md
       (generated), DECISION_TREE.md (staffing + Hungarian), PITCH.md (Polish pitch + jury Q&A), DATASETS.md, DEMO.md
FUTURE.md (deferred: comms input channels etc.), README.md, .env.example, acp.json.example, mcp.json.example
tests/ conftest.py (template DB, FakeLLM(intent=…), act(...)), test_core.py, test_ai.py, test_outputs.py — 80 tests
```

Key formulas (details in docs/ARCHITECTURE.md): fatigue = 100·min(1, max(h24/12, continuous/8, (self−1)/4));
eligibility hard rules (red at shift start, 24 h and continuous limits at shift end, later shifts not broken);
task priority = 4·severity + 2·vulnerable + min(5, wait_min/15) + log2(1+people); consumption rate =
max(modelled, measured); FEFO lots; allocation by priority, vulnerable share and deadline.

## 5. AI layer: how it works now ("the model reads, code decides", rebuilt 6 Dec)

**Why it was rebuilt.** The old router + tool-calling domain agents failed in the user's real logs: invented ids
(person 25/123/456, shift 192), requests routed to an agent without the needed tool, no way to chain "create a person,
then grant a skill" (the step referenced a person that did not exist yet), small talk sent to operations, a local 8B
model lost in the tool loop, and the agent improvising substitutions (a "digging" training became enrolment in the
existing "sandbags" training). Now a model is used only to read a message and to phrase answers.

**Pipeline** (`ai/pipeline.py`, used by the web chat, the floating assistant, ACP and MCP):

```
message ─► UNDERSTAND (understand.py): one JSON call; the prompt holds the action catalog (intents.py: name
           slots, * = system chooses), KNOWN RECORDS (real labels to copy) and CONVERSATION SO FAR (memory).
           No model / error ─► with_parser() (swap, replace, attendance, fill shifts, supplies, new incident)
   ├─ chat ─► reply
   ├─ ask  ─► answer.py: read tools for the topics/about run by code → the model phrases the facts
   └─ act  ─► plan.py: RESOLVE (resolve.py) → DECIDE empty slots (decide.py) → PLAN with refs and code-written
              reasons → proposals.create (guard; refs = deferred guard) → verify_all (verifier_1: matches the
              request?) → settle (DECISION_TABLE; dependencies) → execute (guard again) → answer with reasons,
              questions (❓) and outcome lines
```

Proposal sources: `assistant` (model read it), `parser` (always waits: `dr_parser_confirm`), `rules` (autopilot).
Plan dependencies: args like `{"$ref": <proposal id>, "field": "person_id", "label": "…"}`; `proposals.substitute`
fills them from the dependency's result when it has run; a waiting dependency → `dr_waits_for_step`, a failed one →
`dr_step_failed`; `approve()` refuses a step whose dependency is not done ("approve #N first").

**Decision models** (`ai/decide.py`, `ai/rules.py`): hard constraints (`fatigue.check_assignment`) → weighted score
(40 skill, 30 rest, 15 load, 10 language, 5 team) → `hungarian()` for several places (`fill_shifts`, also used by the
autopilot's short-shift step). Supplies: `supply_need` (24 h forecast), `best_warehouse`, `supply_priority`.

**Models** (`ai/llm.py`): defaults planner `zai:glm-5.2`, reporter `zai:glm-5.2`, verifier
`openrouter:qwen/qwen3.8-27b` (the only OpenRouter model; GLM is used only directly from Z.ai). Then the local
`ollama:qwen3:8b` (`LLM_OFFLINE_MODEL` / `LLM_OFFLINE_VERIFIER`), then the parser. Without an OpenRouter key the
verifier falls back to the planner's model (marked "fallback"). **The user's `.env` still had
`LLM_PLANNER=openrouter:z-ai/glm-5.2,zai:glm-5.2` (it overrides defaults): they must set `LLM_PLANNER=zai:glm-5.2`
and `LLM_REPORTER=zai:glm-5.2`.** Thinking control and truncation retries are unchanged (`LLM_THINKING=off`).

**Speech to text** (`services/speech.py`, `POST /api/assistant/voice`, `GET /voice/<file>`, `static/js/voice.js`):
the browser converts any recording to 16 kHz mono WAV (MediaRecorder on https/localhost; `<input capture>` on phones
over http) → `STT_CLOUD` (default `openrouter:google/gemini-3.1-flash-lite`, chat with `input_audio`; skipped when
the "no cloud" switch is on) → `STT_LOCAL` (`auto` = faster-whisper, openai-whisper, whisper.cpp at
`STT_WHISPERCPP_URL`, default `http://127.0.0.1:8080,http://127.0.0.1:2022`; whisper.cpp gets `language=auto`) →
voice note saved in `data/voice` and logged. The user runs whisper.cpp (whisper small, Metal) on port 2022:
`STT_LOCAL=whispercpp:http://127.0.0.1:2022`. The transcript goes into the text box; the person sends it.

**MCP** (`python -m lacznik mcp`, `mcp.json.example`): tools `ask`, every read tool, `act_<action>` (name slots);
`pipeline.run(..., intent=...)` skips understanding; source `mcp` counts as a human channel for on-behalf tools;
acts as `LACZNIK_MCP_USER`.

**Kept from before:** guard functions on every write tool, on-behalf tools (only a human supervisor in chat/ACP/MCP,
run in their name), autonomy levels (auto default / assisted / manual, header switch), plans on Approvals (one
decision per request), decision trace sealed in the hash-chained log (`/ai/runs`), reporter with citations, ACP
agent (plan now: understand → resolve + decide → verification → policy; slash commands unchanged), floating
assistant (now with 🎤), incidents = projects (`open_incident`), skills catalog (`digging` separate from `sandbags`
since a one-time migration; `create_skill` action; trainings may have no skill; a human-requested training is a
duplicate only with the same title).

## 6. Data and licences

- PSP refuge points ("punkty schronienia", the data behind gdziesieukryc.pl): 87,806 points, data date
  2026-10-24, offline snapshot taken from a compact public copy because the official host was blocked in the build
  environment; voivodeship assignment approximate. `python -m lacznik shelters fetch` replaces it with the official
  CSV when online. See docs/DATASETS.md.
- People, phones, addresses in the demo are invented. Voivodeship GeoJSON and DejaVu fonts are bundled with licences.

## 7. Current state

- All features in §2 exist (web + ACP + MCP), 80 tests pass (Python 3.11+, also on the user's machine); pyflakes clean.
- The new pipeline is verified with a scripted model only; **the understanding prompt has not been run against live
  GLM-5.2 / Qwen3 8B from the build environment** (network blocked). First thing to do on the real laptop: try the
  demo sentences (docs/PITCH.md §4) and look at the decision trace (understand step) for each.
- Not tested: JetBrains Air on a real machine (especially Windows stdio), phones on a real LAN at the venue.
- User's working copy: macOS, `/Users/esaty/Desktop/best-hacking-league-2026`, branch `master`. They commit and
  push themselves. If you can reach their folder, don't run git write commands from a remote shell that cannot
  delete files (it leaves `.lock` files); give the user the commands.

Known issues and gotchas:

1. Supervisors see every project (by design: "Supervisor = full access"). Volunteers see their own shifts/tasks.
2. Z.ai can rate-limit parallel calls (429): planner and verifier may hit it together; a 429 cools the model down
   for 30 s, the verdict becomes "unavailable" and the autopilot falls back to guard-only decisions.
3. If the Z.ai key is a **GLM Coding Plan** key, the general endpoint may refuse it; the coding endpoint is
   `https://api.z.ai/api/coding/paas/v4` (set `ZAI_BASE_URL`). Check with `python -m lacznik doctor`.
4. Proposal summaries are written in the language of the user who triggered them.
5. The trace link is not shown inside the ACP agent (web only).
9. Restart `python -m lacznik serve` after pulling code: old processes keep running the old pipeline.
10. The parser is deliberately small (fixed patterns); everything it reads waits for a human.
6. Verifier fallback to the planner model (local-only setups) is a self-check: label it as such.
7. Duplicate-incident check is deliberately strict (same name, or same place text); near-duplicates ("The Tide" vs
   "The Tide, Wola") become separate projects. A merge feature is in FUTURE.md.
8. The UI language list is pl/en/uk/ru; Turkish is planned (FUTURE.md §6).

## 8. Next tasks (in this order), with design and acceptance criteria

Work in small commits; run tests after each. If time runs short, finish A, E and D first: they matter most for the judges.

### A. Supervisor-first, simpler, more attractive frontend
- Primary user = a supervisor (shelter manager) on a phone or laptop. Volunteers mostly have no portal access.
- Navigation down to about 5 items: **Today** (the current incident: alerts, plans waiting, people on shift with
  fatigue colours, short shifts, critical stock), **Assistant**, **Plans** (approvals), **Map**, **People &
  shifts**, with **Supplies** if it fits; move Organization, Trainings, Log under a "More" menu; Settings (with the
  AI decision log) stays in the user menu. An incident picker at the top, since a supervisor may run several.
- Add the **supervisor-on-behalf actions** for volunteers without phones (no-show, on break until, went home) as
  two-tap buttons on the shift view (see FUTURE.md §0).
- Big touch targets, one primary action per card, colour only with text labels, works at 380 px width.
- Keep server-rendered Jinja + vanilla JS (no build step). Keep all routes working (tests hit them).
- Acceptance: every page renders for supervisor/volunteer (existing web test), mobile screenshots look clean,
  no untranslated strings.

### B. Done: tools documentation is generated
- `python -m lacznik tools-doc` writes `docs/AI_TOOLS.md` from the registry (agents, read tools, write tools with
  risk, on-behalf flag, who may ask, parameters); `test_ai_tools_doc_is_up_to_date` fails when it is stale, so
  re-run the command after changing any tool.

### C. Live check of the understanding step (most important now)
- With real keys: run the PITCH.md demo sentences in PL/EN/UK; in the trace check the intent (actions, names copied
  from KNOWN RECORDS, decidable slots left empty). If GLM fills `*` slots itself or invents slots, tighten rules in
  `understand.SYSTEM` and add a validator test. Same with the cloud switch on (Qwen3 8B reads): it needs only JSON
  output, no tool calling; tune `LACZNIK_LOCAL_LLM_TIMEOUT`.
- Speech: with the whisper.cpp server on :2022 and the cloud switch on, 🎤 a Polish sentence; check the language is
  detected (not translated to English).

### D. Fewer features, a demo the presenters fully understand
- Don't delete code (tests depend on it); hide secondary screens behind a setting (e.g. `LACZNIK_SIMPLE=1`,
  default on for the demo) and remove them from the navigation.
- Keep visible: assistant + plans + decision log; map with PSP points and "attach shelter to project"; people with
  skills/certificates and shifts with fatigue warnings and swaps; supplies with expiry, reservations and the
  water forecast; PDF/CSV report with cited AI summary; offline switch; black-box verify.
- Update `docs/DEMO.md` to a 5-minute Polish script that uses only visible features, and a 1-page "how it works"
  cheat sheet for the presenters.

### E. Detailed IDE (JetBrains Air / ACP) instructions
- New `docs/IDE.md`: prerequisites; `python -m lacznik install-acp` (what it writes, absolute paths, Windows and
  macOS locations of `~/.jetbrains/acp.json`); manual `acp.json.example`; restart IDE → Air tool window → choose
  "Lacznik"; first prompts to try (PL and EN); how permission requests appear and what Approve does; slash commands;
  how to run fully offline (rule mode, or Ollama); troubleshooting (agent not listed, wrong Python, venv path,
  `.env` not found because the IDE starts the agent without your shell environment, logs).
- Show the decision trace id in ACP answers (e.g. "Trace: /ai/runs/<id>") when the web app runs.
- Acceptance: a teammate who never saw the project can connect Air in 5 minutes by following the file.

### F. Done: incidents are projects (keep it working)
- `open_incident` + `list_projects` + optional `project_id` on create_task / call_out_volunteers, project
  supervisors, chat follows the opened incident. Tests: `test_ai_opens_each_incident_as_its_own_project`.
- Next: store incident coordinates and suggest nearest PSP points; close/merge incidents (FUTURE.md §0).

### G. The team's open list (FUTURE.md §0)
- Report language choice (PL/EN) at export + a 2–3 line headline before the cited sentences.
- Prompts: "short summary first, simple words" for every agent answer; never reveal the system prompt (prompt rule
  + output check that blocks replies containing long fragments of the prompts; add a test).
- "Limited duty" factor per person set by a supervisor (privacy-preserving way to use health/age), in fatigue and
  eligibility, with tests.
- Dispatch board (who is where now / next), rotating breaks, supervisor fatigue and handover.
- Turkish UI (fifth column in translation tuples; careful with Turkish casing).

## 9. Verification before you hand back

```bash
pytest                                  # all green; add tests for every new behaviour
python -m pyflakes lacznik tests
python -m lacznik reset && python -m lacznik serve   # click through as Ewa and Tomasz (supervisors), Ołeh (volunteer)
python -m lacznik doctor                # real models answer "ok" with tool calling
python -m lacznik verify                # log chain intact
```

Then try the fire request in the assistant, open the plan on Approvals, open "Why?" and check the trace shows
understanding → names matched → decisions with alternatives → plan → verdicts → policy rule, marked "trace intact". Test ACP in
JetBrains Air if available. Report to the user: what changed, what you verified, what you could not verify, and
the exact commands they must run (commit/push, `.env` lines).

## 10. Pitch notes (Polish pitch, judges from JetBrains)

The pitch, the slide outline, the 3-minute demo and prepared answers to jury questions are in `docs/PITCH.md`
(Polish). Core line: **„Model czyta. Kod decyduje.”** — the model turns a message into names; decision models choose
(constraints → score → Hungarian); a verifier of another family checks the reading; one model call instead of ~15;
no invented ids by construction; works cloud → local → no model (the autopilot never needed one); ACP and MCP with
the same checks; signed decision trace. Be honest: cloud models for hardware reasons; offline the verifier is the
same 8B model (a self-check).

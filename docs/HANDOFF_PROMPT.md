# Handoff prompt: continue building Łącznik (BHL 2026, AI challenge)

> Paste everything below the line into a new agent session and attach the repository
> (`https://github.com/joleksia/best-hacking-league-2026`, branch `master`, or the team's local folder).
> State as of Saturday 5 Dec 2026, ~20:15 CET.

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
3. **Keep all 48 tests green** (`pytest`) and `pyflakes lacznik tests` clean after every change. Add tests for every new
   behaviour (the suite uses a scripted fake model, `tests/conftest.py::FakeLLM`).
4. **Python 3.11+** (FastAPI 0.165.2 requires it). Pinned versions are in `requirements.txt`; don't bump without need.
5. **Offline first.** Every feature must work in rule mode (no model reachable). Cloud models are optional.
6. **Four languages** for every UI string: Polish (primary), English, Ukrainian, Russian, as 4-tuples in
   `lacznik/i18n_ui.py` (UI) or `lacznik/i18n.py` (log/outcome text). A test fails on untranslated template text.
7. **Agents propose, code decides, humans approve.** Never let a model write to the database directly; every write
   goes through a proposal → guard → verifiers → policy (see §5).
8. Read before you edit; match the existing style (small functions, services raise `ServiceError` with translated
   messages, app-side timestamps via `db.ts()`, hash-chained log via `logbook.add`).
9. Ask the user only when a choice is theirs and costly to undo. Otherwise pick the sensible default and say so.
10. Physical facts (delivery done, fuel added, person checked out) are recorded by humans only; skills, certificate
    verification and training results are granted by human staff only.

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

Demo accounts (PIN **1234**): Ewa Zielińska (admin), Tomasz Wójcik (staff, shelter manager, shelter A), Agnieszka
Lewandowska, Piotr Kamiński (logistics), Maria Dąbrowska (medical), Oksana Melnyk (staff); volunteers Anna Kowalska,
Ołeh Kowalenko, Kacper Mazur, Zofia Krawczyk, Michał Piotrowski, Natalia Grabowska, Jan Pawlak.

Seeded problems the agents/autopilot should find: Anna would break the 24 h limit on tonight's medical shift
(Ołeh is a rested, first-aid, Ukrainian-speaking replacement); generator operator Michał would exceed continuous
hours; drinking water at shelter A under 12 h with no reservation; infant formula expiring in 4 days and an expired
ration lot; generator under 6 h of fuel; urgent unassigned water-delivery task; pending first-aid certificate;
first-aid training tomorrow.

## 4. Repository map

```
lacznik/
  __main__.py        CLI (setup, reset, serve, acp, install-acp, doctor, shelters, backup, verify, tamper)
  config.py          paths, .env loader (existing env vars win), limits: MAX_HOURS_24H, MAX_CONTINUOUS_H,
                     FATIGUE_RED, STOCK_CRITICAL_H, LLM_TIMEOUT_S, MAX_AGENT_STEPS=6, MAX_PROPOSALS_PER_RUN=6
  db.py              SQLite helpers, tx() = BEGIN IMMEDIATE, frozen_time for seeding, init_db runs schema.sql
                     (CREATE IF NOT EXISTS, so new tables appear in old DBs at startup; new COLUMNS need a migration)
  schema.sql         all tables (organizations, clusters, teams, people, skills, certificates, trainings, shifts,
                     shift_assignments, projects, tasks, sites, shelters, warehouses, items, lots, reservations,
                     assets, log, notifications, proposals, ai_runs, ai_steps, reports, sessions, chat_messages…)
  logbook.py         hash-chained "black box" log (SHA-256, prev_hash), verify_chain()
  seed.py            demo scenario (events executed through services with frozen clocks)
  i18n.py, i18n_ui.py  translations (4-tuples pl, en, uk, ru); t(key, lang, **kw)
  services/          business rules, no AI: people (skills, certs, trainings), fatigue (score, eligibility,
                     candidates, call_out), inventory (FEFO lots, reservations, transfers, forecast, expiry,
                     assets/generators), projects (projects, tasks, priority, sites, occupancy), shelters (PSP data),
                     reports (PDF/CSV), situation (alerts), notify
  ai/
    llm.py           OpenAI-compatible client for every provider, failover chains, thinking control, doctor()
    tools.py         17 read tools + 12 write tools (ToolContext carries conn, actor, project_id, run_id, trace)
    agents.py        router + 4 domain agents, tool loop, verification, one revision round, policy, answer
    proposals.py     proposal lifecycle, guard, decide_explained (rule codes), execute, approve/reject, plans
    verify.py        two verifier roles in parallel, strict JSON verdicts
    trace.py         decision trace (ai_runs, ai_steps), SHA-256 sealing in the log, integrity check, JSON export
    rules.py         deterministic planner + rule-mode chat answer
    reporter.py      report summary with [#id] citations, code checks, verifier check, deterministic fallback
    autopilot.py     background cycle: alerts → notifications → agents (or rules) → proposals; backups
  acp_agent.py       ACP stdio agent (plan streaming, tool calls, session/request_permission, slash commands)
  web/app.py         ~95 routes; templates/ (base, dashboard, me, assistant, map, projects, project, shifts,
                     people, person, person_form, org, trainings, training, logistics, approvals, ai_runs,
                     ai_run, log, notifications, settings, login, macros); static/css/app.css, static/js/*.js
data/shelters/psp_snapshot.csv.gz   87,806 PSP refuge points, data date 2026-10-24 (offline copy)
docs/  ARCHITECTURE.md (formulas, AI layer, policy), DATASETS.md, DEMO.md (5-min script), screenshots/
FUTURE.md (deferred: comms input channels etc.), README.md, .env.example, acp.json.example, requirements.txt
tests/ conftest.py (template DB per session, FakeLLM), test_core.py, test_ai.py, test_outputs.py — 48 tests
```

Key formulas (details in docs/ARCHITECTURE.md): fatigue = 100·min(1, max(h24/12, continuous/8, (self−1)/4));
eligibility hard rules (red at shift start, 24 h and continuous limits at shift end, later shifts not broken);
task priority = 4·severity + 2·vulnerable + min(5, wait_min/15) + log2(1+people); consumption rate =
max(modelled, measured); FEFO lots; allocation by priority, vulnerable share and deadline.

## 5. AI layer: how it works now

**Providers** (`ai/llm.py`): `provider:model` specs in failover chains per role. Providers: `openrouter`, `zai`
(base `https://api.z.ai/api/paas/v4`, override with `ZAI_BASE_URL`), `ollama` (`http://localhost:11434/v1`),
`lmstudio`, `llamacpp`, `custom`. A failing model cools down (60 s network, 30 s other, 300 s for 401/403/404).

Current user `.env` (keys masked): `ZAI_API_KEY` set, `OPENROUTER_API_KEY` empty,
`LLM_PLANNER=openrouter:z-ai/glm-5.2,zai:glm-5.2`, verifiers named as OpenRouter models. Recommended verifier lines
(the user must edit `.env` by hand):

```
LLM_VERIFIER_1=openrouter:qwen/qwen3.8-27b,zai:glm-4.7
LLM_VERIFIER_2=openrouter:deepseek/deepseek-v4.1-flash,zai:glm-5.1
LLM_THINKING=off
```

Even without that edit, `chain()` now auto-adds the default chain's configured models for a verifier role that has
no usable model (Z.ai key only → `zai:glm-4.7`, `zai:glm-5.1`), and as a last resort the planner's models; Settings
marks them "fallback". Same-family verifiers are weaker checkers: say so honestly in the pitch.

**Thinking / truncation fix:** GLM 5.x thinks by default and reasoning tokens count against `max_tokens`, which
caused cut-off or empty answers. `LLM_THINKING=off|low|on` (default off): Z.ai `thinking: {"type": "disabled"}`,
falling back to `{"type": "enabled"}, reasoning_effort: "low"` (GLM-5.3 refuses "disabled"); OpenRouter
`reasoning: {effort: "low", exclude: true}`. On HTTP 400/422 the next variant is tried, then `response_format` is
dropped. If `finish_reason == "length"` with no usable output the call is retried with 3× budget (cap 16,000).

**Pipeline** (`ai/agents.py`):

```
request ─► router (planner model, JSON: agents, language, reason; keyword fallback; incident words force
           ["operations","people"]) ─► 1–2 domain agents (people · logistics · operations · reports), tool loop
           (max 6 steps). Read tools return facts; write tools create PROPOSALS (max 6 per request, autopilot 18;
           extra write calls get an error telling the agent to combine needs)
        ─► guard (code: permissions, skills, fatigue, stock, duplicates…) ─► blocked
        ─► verifier_1 ‖ verifier_2 (fresh DB facts from each tool's facts(), not the planner's summary)
        ─► any rejection → one revision round by that agent
        ─► policy decide_explained(): rule codes dr_guard, dr_both_reject, dr_doubt, dr_verified,
           dr_risk_needs_human, dr_rules_offline, dr_one_verifier, dr_no_verifiers
        ─► executed | pending (waits for a human) | rejected | blocked ─► hash-chained log
```

Autonomy setting (Settings): `manual` (nothing runs alone) · `assisted` (low risk runs when both verifiers approve)
· `auto` (demo default: low + medium when both approve; high risk always waits). Model proposals with no verifier
answering always wait for a human; deterministic rule-planner proposals may run within the same risk limits.

**Tools** (`ai/tools.py`). Read (17): situation, list_people, person_profile (redacted: no phone/address/blood/
allergies), fatigue_board, list_shifts, shift_candidates, task_candidates, list_trainings, list_tasks, list_sites,
find_shelters, stock_status, forecast, expiring_stock, assets_status, allocation_plan, project_log.
Write (12, risk): assign_task (medium), create_task (medium, volunteers may propose), assign_shift (medium),
swap_shift (medium), relieve_person (medium), call_out_volunteers (medium: creates a shift for N people and assigns
the best eligible, rested volunteers, notifies staff if short), notify_people (low), reserve_stock (medium),
add_status_update (low), schedule_training (medium), record_occupancy (medium; only a number the human wrote),
activate_shelter (high). Each write tool has guard(), describe(), facts().

**Plans (new):** pending proposals are grouped by `run_id`; Approvals shows one card per request with a checkbox
per step: *Approve selected* runs ticked steps in order (guard re-run) and rejects unticked ones; *Reject whole
plan*. Routes `POST /plans/{run_id}/approve` (form `ids`), `POST /plans/{run_id}/reject`.

**Decision trace (new):** `ai/trace.py`, tables `ai_runs` + `ai_steps`. Steps: route (agents, method, reason,
model), thought (agent's visible text between tool calls; provider reasoning if thinking is on and returned),
read (args + compact result), proposal (args, stated reason, guard), verify (facts + both verdicts with model),
revise, decision (rule code, autonomy, risk, votes), error, mode, answer. A run with proposals is sealed: SHA-256 of
its steps goes into a log entry (`log_ai_run`), and `/ai/runs/{id}` shows "trace intact" or "does NOT match".
Pages: `/ai/runs` (list), `/ai/runs/{id}` (timeline + current status with approve buttons), `/ai/runs/{id}.json`.
Links: "Why?" on every proposal card, "🧭 AI decision log" on Approvals, "Show reasoning" after each assistant
answer (staff). Autopilot runs (AI and rule planner) are traced too.

**Other AI parts:** rule mode (`ai/rules.py`) answers from computed facts and plans fixes without any model;
reporter (`ai/reporter.py`) writes the report summary with `[#id]` citations, code rejects unknown ids and numbers
not present in the cited entries, then a verifier checks; deterministic fallback summary. ACP agent streams the
pipeline as an ACP plan, shows tool calls, asks `session/request_permission` for pending proposals; slash commands
`/status /approvals /autopilot /report /verify /offline on|off /lang`.

## 6. Data and licences

- PSP refuge points ("punkty schronienia", the data behind gdziesieukryc.pl): 87,806 points, data date
  2026-10-24, offline snapshot taken from a compact public copy because the official host was blocked in the build
  environment; voivodeship assignment approximate. `python -m lacznik shelters fetch` replaces it with the official
  CSV when online. See docs/DATASETS.md.
- People, phones, addresses in the demo are invented. Voivodeship GeoJSON and DejaVu fonts are bundled with licences.

## 7. Current state

- All features in §2 exist (web + ACP), 48 tests pass on Python 3.11, 3.12, 3.13; pyflakes clean.
- Verified locally with a scripted model; **not verified against live Z.ai from the build environment** (network
  blocked there). The user has seen real GLM answers (they were being cut off; now fixed).
- Not tested: JetBrains Air on a real machine (especially Windows stdio), phones on a real LAN at the venue.
- User's working copy: macOS, `/Users/esaty/Desktop/best-hacking-league-2026`, branch `master`. They commit and
  push themselves. Remote tools cannot delete files there, so `git commit` from a remote shell would leave `.lock`
  files: don't run git write commands in that folder; give the user the commands.

Known issues and gotchas:

1. **Every assistant request attaches to the first active project** (`projects.default_project_id`). A new
   incident at a new place (e.g. "fire at The Tide") lands in the Mokotów blackout project. → task F below.
2. **No per-project visibility:** every staff member sees every project. → task G.
3. Z.ai can rate-limit parallel calls (429): the two verifiers and the planner may hit it together; a 429 cools
   the model down for 30 s and verdicts become "unavailable" (then the plan waits for a human, which is safe).
4. If the user's Z.ai key is a **GLM Coding Plan** key, the general endpoint may refuse it; the coding endpoint is
   `https://api.z.ai/api/coding/paas/v4` (set `ZAI_BASE_URL`). Check with `python -m lacznik doctor`.
5. Proposal summaries are written in the language of the user who triggered them.
6. The trace link is not shown inside the ACP agent (web only).
7. Verifier fallback to the planner model (local-only setups) is a self-check: label it as such.

## 8. Next tasks (in this order), with design and acceptance criteria

Work in small commits; run tests after each. If time runs short, finish A, F, E and D first: they matter most for
the judges.

### A. Staff-first, simpler, more attractive frontend
- Primary user = shelter manager / staff on a phone or laptop. Admin view is secondary (offline mode will rarely
  have an admin; at most 1–2 projects).
- Navigation down to about 5 items for staff: **Today** (dashboard for *my* project: alerts, plans waiting,
  people on shift with fatigue colours, critical stock), **Assistant**, **Plans** (approvals), **Map**, **People &
  shifts**, with **Supplies** if it fits; move Organization, Trainings, Log, Settings under a "More" menu or the
  user menu. Volunteers keep "Me" only (+ assistant if useful).
- Big touch targets, one primary action per card, colour only with text labels, works at 380 px width.
- Keep server-rendered Jinja + vanilla JS (no build step). Keep all routes working (tests hit them).
- Acceptance: every page renders for admin/staff/volunteer (existing web test), mobile screenshots look clean,
  no untranslated strings.

### B. Clear documentation of what the LLM can use
- Generate `docs/AI_TOOLS.md` **from the registry** (e.g. `python -m lacznik tools-doc`): for each agent its persona
  and tools; for each tool name, read/write, domains, risk, minimum role, parameters (with descriptions), required
  params, what the guard checks, what facts verifiers get. Add the policy rule codes and the trace step kinds.
- Add a test that fails when `docs/AI_TOOLS.md` is out of date with `REGISTRY`.

### C. Qwen, ready for offline use
- Planner and verifiers must run on local Ollama models with **no code change**, only `.env`. Example local
  setup to document and test with `doctor`: planner `ollama:qwen3:8b` (or the current Qwen size that fits the
  laptop), verifiers from other families (e.g. a Gemma and a Llama/Phi/Mistral model) so verification stays
  independent. Check current model names and tool-calling support in the Ollama library before writing them.
- Qwen3 models think by default; find the current, documented way to switch thinking off on Ollama's
  OpenAI-compatible endpoint (verify in Ollama docs; don't guess) and add it to `_reasoning_variants()` for
  `ollama`/`lmstudio`/`llamacpp`, with the same "drop the option on HTTP 400/422" fallback.
- `_parse_message()` already handles `<tool_call>{…}</tool_call>` text and strips `<think>…</think>`; add tests
  with Qwen-style outputs. Add OpenRouter Qwen as a cloud stand-in (`openrouter:qwen/...`).
- Document RAM/CPU expectations and timeouts (`LACZNIK_LLM_TIMEOUT`, default 60 s) for small laptops.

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

### F. The assistant creates projects (new incident = new project)
- Recommended: one composite write tool `open_incident` (risk **high** → always a human decision, which is fine as
  one plan) that atomically creates: a project (name, area/location text, optional coordinates or PSP point,
  lead/supervisor chosen from eligible staff), the incident task (severity, people affected, unconfirmed numbers
  in the description), optional volunteer call-out (count, skill) and optional supplies task listing all items.
  One proposal = one decision; guard checks staff exists and is active, no open project with the same
  name/location, counts in range. Implement in services (`projects.create_project` exists) inside one transaction.
- Router/persona: a report of an incident at a place that has no active project → operations proposes
  `open_incident`; follow-up messages about that place use that project. Give agents a `list_projects` read tool
  and let `ToolContext.project_id` follow the project chosen for the session (store the current project per chat
  session; the web assistant should show and let the user switch it).
- Acceptance tests: the user's fire example ("The Tide… 89 people… ~8 missing… min 5 volunteers… 30 l water, 50
  sandwiches, medical packs 5–10, 20 AA batteries") with FakeLLM produces **one** pending plan whose execution
  creates a new project with lead, task, call-out shift and a supplies task in that project; nothing lands in
  the Mokotów project.

### G. Roles and visibility
- Admin sees every project. Staff see only projects where they are lead or member (new `project_members` table:
  project_id, person_id, role lead|member; seed it). Volunteers see their own shifts/tasks and their project.
- Filter dashboards, project lists, tasks, shifts, sites, plans, decision log and reports by the user's projects;
  return 403 for other projects' URLs. Add a "current project" selector for users with more than one.
- Agents must use only the actor's projects (ToolContext.project_id validated against membership).
- Tests: staff A cannot open project B pages or approve its proposals; admin can.

## 9. Verification before you hand back

```bash
pytest                                  # all green; add tests for every new behaviour
python -m pyflakes lacznik tests
python -m lacznik reset && python -m lacznik serve   # click through as Ewa (admin), Tomasz (staff), Ołeh (volunteer)
python -m lacznik doctor                # real models answer "ok" with tool calling
python -m lacznik verify                # log chain intact
```

Then try the fire request in the assistant, open the plan on Approvals, open "Why?" and check the trace shows
route → facts read → proposals with reasons → verdicts → policy decision, marked "trace intact". Test ACP in
JetBrains Air if available. Report to the user: what changed, what you verified, what you could not verify, and
the exact commands they must run (commit/push, `.env` lines).

## 10. Pitch notes (Polish pitch, judges from JetBrains)

- Problem: in a crisis, information is chaotic, the network fails, people get exhausted; coordinators make many
  small decisions under time pressure.
- Show: one messy message (the fire report) → one plan of 3 steps → approve in one click → volunteers notified on
  a phone over local Wi-Fi → "Why?" shows facts, reasons, two independent verifiers and the rule that decided,
  sealed in the black box → pull the network: rule mode still swaps a tired volunteer → PDF report with an AI
  summary where every sentence cites log entries → tamper with the log and `verify` catches it.
- Be honest: cloud models today for hardware reasons, same code runs on Ollama; same-family verifiers are weaker
  than mixed families.

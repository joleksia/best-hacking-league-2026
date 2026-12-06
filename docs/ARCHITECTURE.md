# Architecture

```
 phones / laptop browser ──HTTP (LAN)──┐   JetBrains IDE (Air) ──ACP──┐   any MCP client ──MCP (stdio)──┐
   🎤 speech → text                     ▼                              ▼                                  ▼
                              FastAPI web app (lacznik/web)   ACP agent (acp_agent.py)   MCP server (mcp_server.py)
                                        │   autopilot thread           │                                  │
                                        └──────────────┬───────────────┴──────────────────────────────────┘
                                                       ▼
        AI layer (lacznik/ai): understand · resolve · decide · plan · proposals · verify · answer · trace · rules
                                                       ▼
                    services (lacznik/services): people · fatigue · inventory · projects · shelters · reports
                                                       ▼
                         SQLite (WAL) + hash-chained log + versioned backups (data/)
```

One Python package, one SQLite file. The web server and the ACP agent are separate processes on the same
database (WAL mode, `BEGIN IMMEDIATE` for writes, so the log chain stays consistent). Every rule lives in the
services; the UI, the assistant pipeline, the ACP agent and the MCP server call the same functions, so no path can skip a check.

## Data model (main tables)

- `organizations` (tree via `parent_id`) → `clusters` (functional sector) → `teams` (leader) → `people`
- `people`: role supervisor/volunteer (two roles; older databases are migrated automatically in `db.migrate`),
  personal and emergency data, languages, status, self-reported fatigue
- `projects` = incidents (one incident, one project) with `project_supervisors` (many per project, many per person)
- `skills`, `person_skills` (level 1–3, source supervisor/training/certificate, expiry), `certificates` (pending →
  verified/rejected by a human), `trainings`, `training_enrollments`
- `projects` → `tasks`, `shifts` + `shift_assignments`, `sites` (an activated shelter) + `occupancy_reports`
- `work_sessions` (actual check-in/out), `availability` (declared windows)
- `warehouses`, `items` (priority class, per-person-per-day model), `stock_lots` (location, quantity, expiry),
  `stock_moves`, `reservations`, `assets` (fuel level at a time + burn rate)
- `shelters` (PSP reference data), `log` (hash chain), `notifications`, `proposals`, `reports`, `settings`

## Formulas

**Fatigue** (0–100, worst of three ratios, so the reason is always one of them):
```
work       = hours worked in the last 24 h / MAX_HOURS_24H        (12)
continuous = hours without a break of ≥ 1 h  / MAX_CONTINUOUS_H     (8)
self       = (self-reported 1..5 − 1) / 4, if reported in the last 12 h
fatigue    = round(100 · min(1, max(work, continuous, self)))     green < 50 ≤ amber < 80 ≤ red
```

**Shift eligibility** (hard rules, enforced in code for humans and the AI alike): valid skill at the shift's end
(verified certificates/trainings only), not unavailable, inside declared availability, no overlap, projected
hours in the 24 h before the shift ends ≤ 12, projected continuous work ≤ 8 h, fatigue at the shift's start < 80,
after a work block of ≥ 6 h at least 8 h of rest, and taking the shift must not push any later assigned shift over
a limit. Hours worked come from check-ins where they exist and **otherwise from the schedule** (volunteers rarely
use the portal); the part already worked is kept when someone is swapped out or relieved. Projection counts hours
worked, the rest of a shift in progress, and all future assigned shifts. A human supervisor may force an assignment
with a reason (logged as forced); an AI actor never can. The full staffing decision tree is in
[DECISION_TREE.md](DECISION_TREE.md).

**Candidate score** (ranking among eligible people):
`40·skill_level/3 + 30·(1 − fatigue_at_start/100) + 15·(1 − min(hours_7d,40)/40) + 10·language match + 5·same team`

**Task priority** (computed on read, so waiting raises it):
`4·severity(1–5) + 2·vulnerable(0/1) + min(5, waiting_minutes/15) + log2(1 + people_affected)`

**Supply forecast** per site and item:
`rate/h = max(per_person_day · people / 24, measured consumption over the last 24 h)`;
`hours_left = usable on-hand / rate`; critical < 12 h, low < 24 h; `need_for_24h = rate·24 − on_hand − incoming`.
Expired lots are never counted, moved or handed out (FEFO picking, first expiry first out).

**Allocation when stock is short:** reservations ordered by priority (5 first), then share of vulnerable people at
the destination site, then deadline.

**Generator runtime:** `fuel_now = level_at_t − rate · hours since t` (while in use); runtime = fuel_now / rate.

## AI layer: the model reads, code decides

Language models are good at reading messy human messages and bad at reliably choosing among 40 volunteers under
fatigue law, inventing no ids. So the assistant is one pipeline in which a model is used for exactly two things,
**understanding** a message and **phrasing** an answer, and everything that decides is code:

```mermaid
flowchart LR
    M["Message<br/>(chat, 🎤 voice, IDE, MCP)"] --> U["1 UNDERSTAND<br/>language model → intent JSON<br/>actions + names, no ids<br/>(no model: parser)"]
    U -->|question| Q["ASK<br/>code runs read tools for the topics,<br/>model phrases the facts"]
    U -->|actions| R["2 RESOLVE<br/>names → records<br/>fuzzy · Polish endings · Cyrillic · aliases<br/>unclear → a question, never a guess"]
    R --> D["3 DECIDE<br/>decision models fill empty slots:<br/>hard constraints → weighted score →<br/>Hungarian assignment · supply forecast"]
    D --> P["4 PLAN<br/>steps with dependencies<br/>(step 2 uses the person step 1 creates)"]
    P --> G["5 CHECK<br/>code guard → verifier model<br/>(does the plan match the request?) →<br/>policy decision table"]
    G --> A["6 ACT<br/>services → SQLite +<br/>hash-chained log"]
    A --> E["7 EXPLAIN<br/>every step says why;<br/>decision trace (signed)"]
```

| Module | Role |
|---|---|
| `ai/understand.py` | One structured-output call: the message, the **action catalog** (`ai/intents.py`) and the **known records** (real names and labels the model can copy) → `{language, kind: act/ask/chat, actions[{action, args}], ask{topics, about}, reply}`. Validated against the catalog (unknown actions and slots are dropped and logged; `person_id: 12` from a stubborn model becomes `"#12"` that the resolver must confirm). Without a model: a deterministic parser for common commands (swap, replace, attendance, fill shifts, supplies, a new incident) |
| `ai/intents.py` | The catalog, **derived from the tool registry**: every write tool becomes an action whose id parameters are name slots (`person_id` → `person`, `skill_code` → `skill`, `location` → a warehouse/site name). Slots a decision model may fill are marked `*`. Macros: `fill_shifts`, `staffing_review`, `supply_review` |
| `ai/resolve.py` | Entity resolution: folding (case, diacritics, Cyrillic → Latin, w→v), token matching that tolerates Polish inflection ("Annę", "Tomasza", "Iryny") but not different names ("Marek" ≠ "Maria"), ids only if they exist and their label agrees with the words, skill/item aliases in four languages, references to records created earlier in the same plan. Result: one clear match, *ambiguous* (candidates → the assistant asks) or *none* |
| `ai/decide.py` | Decision models. People: hard-constraint filter (`fatigue.check_assignment`: skill valid at shift end, overlap, 12 h / 24 h, 8 h continuous, rest, red fatigue, availability, later shifts) → weighted score `40·skill + 30·rest + 15·load + 10·language + 5·team` → for several places at once the **Hungarian algorithm** (optimal total, no person twice; pure Python, O(n³)). Also: the person's current/next shift, quantity for 24 h from the forecast, the warehouse with stock. Every result carries the reason, the alternatives and why others were excluded |
| `ai/plan.py` | Builds the plan: resolve each slot, fill decidable slots, link references (`{"$ref": step}`), fold a skill for a person created in the same plan into `create_person` (one approval instead of two), write each step's reason from the decision; ambiguity, unknown names and missing data become questions |
| `ai/pipeline.py` | The orchestrator (`run()`), used by the web chat, the floating assistant, ACP, MCP |
| `ai/answer.py` | Questions: topics → read tools run **by code** → facts → the model answers from those facts only (no tool calling, so a small local model can do it); no model → computed summary |
| `ai/proposals.py` | Proposal lifecycle; the autonomy **decision table** (`DECISION_TABLE`); plan dependencies (a step waits while its dependency waits, is blocked if the dependency did not run, gets the real id when it did); guard re-run at execution; human approve/reject; plans |
| `ai/verify.py` | One verifier of another model family (Qwen vs GLM) answers per step: *does this do what the person asked, and do the database facts support it?* — the remaining risk is a misread message, not a bad choice |
| `ai/tools.py`, `ai/tools_admin.py` | 22 read tools, 35 write tools (19 "on behalf" of a supervisor): guard, description, fresh facts, action. Catalogue: [AI_TOOLS.md](AI_TOOLS.md) (generated) |
| `ai/rules.py` | Staffing decision tree (relieve red · swap before a limit · fill short shifts with the Hungarian assignment · ask for volunteers), supply reservations, urgent tasks, skill-gap trainings, overflow; the rule-mode chat answer |
| `ai/autopilot.py` | Every 5 min per active incident: alerts → notifications → **decision models only** (no language model) → verifier as a second opinion when reachable → policy |
| `ai/trace.py` | Decision trace per request: understand, resolve, decide, plan, lookup, proposal, verify, decision, answer, mode, error. SHA-256 of a run with proposals is anchored in the hash-chained log |
| `ai/llm.py` | OpenAI-compatible client: chains per role (planner/reporter `zai:glm-5.2`, verifier `openrouter:qwen/qwen3.8-27b`), then the local `ollama:qwen3:8b`, then the parser/rules; cool-down of failing models; "no cloud" switch |
| `services/speech.py` | 🎤 Speech to text: cloud (`google/gemini-3.1-flash-lite` on OpenRouter, audio input) → local whisper small (faster-whisper, openai-whisper, whisper.cpp or any OpenAI-style server) → voice note kept in the log |
| `mcp_server.py` | MCP over stdio: `ask`, every read tool, every action as `act_<name>` with name slots. The client's model gets no shortcut: same resolution, decision models, guard, verifier, policy, log |

**Why this is safe to run on autopilot.** The model's output is a request, not a decision: it can misread a message
(then the verifier, which sees the request, rejects; or the plan shown in plain language makes it obvious), but it
cannot pick an ineligible volunteer, break a fatigue or rest limit, over-reserve stock, invent an id, record health
data or skip the log. Those are enforced by code that is the same with or without a model, online or offline.

**Who decided decides the policy.** Every step carries an *origin*:

- **human** — a supervisor's own command in the chat, IDE or MCP, where they named the action and every person,
  shift or place ("release Anna", "put Ołeh on the night shift"). The supervisor *is* the approval: it runs at once,
  in any autonomy mode. The code guard still applies (nobody can break the fatigue law through the assistant), and
  the verifier only checks the message was read right (if it thinks not, the step waits for confirmation).
- **ai** — a decision model chose something (who, how much, from where), or the autopilot proposed it: the
  autonomy policy below decides.
- **suggestion** — a follow-up after a command (`ai/followup.py`): "release Anna" leaves her shift short, so the
  assistant asks "put Ołeh there? (score 79/100, priority 26: first aid, 31 vulnerable people)". If nobody free is
  eligible, it proposes moving someone from a clearly less important position in the same incident (priority =
  4·skill criticality + vulnerable people/5 + 4 if running now; move only with a margin ≥ 4). Always waits for a yes
  (button, or "tak" in the chat).

**Autonomy policy (decision table `DECISION_TABLE`, first matching row wins; codes in the trace):**

| Rule | Condition | Outcome |
|---|---|---|
| `dr_guard` | the code guard found a violation (also for a human's command) | blocked |
| `dr_misread` | a human's command, but the verifier says it does not match the message | waits for confirmation |
| `dr_verifier_reject` | the verifier rejected a step the AI chose | rejected |
| `dr_human_command` | a supervisor's own command | executed |
| `dr_suggestion` | a follow-up suggestion | waits for a yes |
| `dr_doubt` | the verifier is uncertain about a step the AI chose | waits |
| `dr_parser_confirm` | read without a model and the AI chose something (or free text like a new incident) | waits |
| `dr_manual` | autonomy = manual | waits |
| `dr_risk_needs_human` | the risk is above what the autonomy level allows (autopilot: low + medium) | waits |
| `dr_verified` | the verifier approved | executed |
| `dr_guard_only` / `dr_rules_offline` | verifier unreachable, guard passed | executed (marked in the log) |
| `dr_waits_for_step` / `dr_step_failed` | a step this one depends on waits / did not run | waits / blocked |

**Fixed planning rules (code, not the model):**

- **Incidents are places.** Tasks, shifts and call-outs carry the place the user named (`place` / `location`). Code
  files the work under a site of an active incident, an active incident whose name or area matches, or one opened
  earlier in the same plan; a place with no incident gets a new incident (project) in the same plan, before the
  work that belongs to it (`plan.incident_for`). The chat then follows the new incident.
- **A team on one job is a shift.** A task has one responsible person; two or more people sent to the same task
  become a shift for the team (headcount, the task's skill, project and site) with everyone on it, and the first
  person as the task's lead (`plan.group_assignments`).
- **Interpreting is per language pair** (`interpreter_uk`, `interpreter_en`, `interpreter_ru`, `interpreter_de`):
  "interpreter" for someone who speaks en, ru, uk means all three.
- **New people can be used in the same message** — in single slots and in lists (enrol them, put them on a shift):
  references are filled in when the step that creates them has run.

**In the chat** the cards approve and reject in place (`static/js/cards.js`, `POST /api/proposals/{id}/approve|reject`):
other cards stay, follow-ups appear after the card that caused them, *Approve all* runs them in order, and what
still waits comes back after a page change (`GET /api/assistant/history` → `pending`).

**Plans.** Pending proposals are grouped by request (`run_id`): one decision per request on *Approvals*. Approving
runs the ticked steps in order (each guarded again; dependent steps receive the ids created by earlier ones).

**Risk levels:** low — notifications, status updates, log notes. Medium — assignments, swaps, relief, call-outs,
a new incident, reservations, new tasks, trainings, records the supervisor reports. High — opening a shelter site.

**What the AI cannot do at all:** record "on behalf" facts without a supervisor asking in the chat, IDE or MCP;
store or show health data; show contact details; approve its own proposals; act on an ambiguous name.

## Offline behaviour

| Lost | What still works |
|---|---|
| Internet | Web app on the laptop, phones over local Wi-Fi/router, map (PSP snapshot + outline), all records, reports, ACP agent; models fall back to the next provider in the chain |
| All models | The parser reads common commands (its plans wait for a human), questions get the computed summary, the autopilot is unchanged (it never needed a model), all guards, reports with the deterministic summary; 🎤 recordings are kept as voice notes |
| Laptop power | Versioned backups in `data/backups` (copy to a USB stick); the database is a single file |

## Extending

- New action: add a write tool with `_w(...)` (guard, describe, facts) in `ai/tools.py`; it appears in the action
  catalog automatically (id parameters become name slots). If code should choose a slot, add it to `DECIDABLE` in
  `ai/intents.py` and a decision in `Builder.decide_missing` (`ai/plan.py`).
- New question topic: add read tools to `TOPIC_TOOLS` in `ai/answer.py`.
- New provider: add a preset to `PROVIDERS` in `ai/llm.py` (any OpenAI-compatible endpoint works via `custom`).
- New language: add a fifth element to every entry in `i18n.py` / `i18n_ui.py` (the test enforces completeness).

## Security and privacy notes (MVP)

PIN login with salted PBKDF2 hashes and HTTP-only session cookies; role checks in every service call; special-
category health data visible only to the person and supervisors and never sent to models. Not done yet (see FUTURE.md):
HTTPS on the LAN, CSRF tokens, encryption at rest, session expiry policy, audit of reads. `LACZNIK_DEMO=1` enables
a role switcher without PIN for demos; set it to 0 for real use.

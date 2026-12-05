# Architecture

```
 phones / laptop browser ──HTTP (LAN)──┐          JetBrains IDE (Air) ──ACP over stdio──┐
                                        ▼                                                  ▼
                              FastAPI web app (lacznik/web)                 ACP agent (lacznik/acp_agent.py)
                                        │   autopilot thread                              │
                                        └──────────────┬──────────────────────────────────┘
                                                       ▼
                         AI layer (lacznik/ai): llm · tools · agents · verify · proposals · rules · reporter
                                                       ▼
                    services (lacznik/services): people · fatigue · inventory · projects · shelters · reports
                                                       ▼
                         SQLite (WAL) + hash-chained log + versioned backups (data/)
```

One Python package, one SQLite file. The web server and the ACP agent are separate processes on the same
database (WAL mode, `BEGIN IMMEDIATE` for writes, so the log chain stays consistent). Every rule lives in the
services; the UI, the agents and the ACP agent call the same functions, so no path can skip a check.

## Data model (main tables)

- `organizations` (tree via `parent_id`) → `clusters` (functional sector) → `teams` (leader) → `people`
- `people`: role admin/staff/volunteer, personal and emergency data, languages, status, self-reported fatigue
- `skills`, `person_skills` (level 1–3, source staff/training/certificate, expiry), `certificates` (pending →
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

**Shift eligibility** (hard rules, enforced in code for humans and agents alike): valid skill at the shift's end
(verified certificates/trainings only), not unavailable, inside declared availability, no overlap, projected
hours in the 24 h before the shift ends ≤ 12, projected continuous work ≤ 8 h, fatigue at the shift's start < 80,
and taking the shift must not push any later assigned shift over a limit. Projection counts hours worked, the rest
of a shift in progress, and all future assigned shifts. A human staff member may force an assignment with a
reason (logged as forced); an AI actor never can.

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

## AI layer

| Module | Role |
|---|---|
| `ai/llm.py` | OpenAI-compatible client, provider presets, failover chains per role, cool-down of failing models, text tool-call parsing for local models, `doctor()` |
| `ai/tools.py` | 17 read tools and 12 write tools. Read tools return computed facts (redacted person views). Write tools are proposals with a deterministic guard, a human-readable description and a fresh-facts function for verifiers |
| `ai/agents.py` | Router (JSON) → domain agents (tool loop, max 6 steps) → verification → one revision round → policy → answer with code-generated outcome lines |
| `ai/verify.py` | Two verifier roles in parallel, strict JSON verdicts approve/reject/uncertain |
| `ai/proposals.py` | Lifecycle, de-duplication, autonomy policy, execution (guard re-run at execution time), human approve/reject |
| `ai/rules.py` | Deterministic planner (fatigue swaps/relief, reservations, urgent assignments, training for skill gaps, overflow suggestions) and the rule-mode chat answer |
| `ai/reporter.py` | Report summary: snapshot entry → model sentences with citations → code checks (unknown ids, numbers not in cited entries) → verifier check; deterministic fallback |
| `ai/autopilot.py` | Background cycle: alerts → notifications → agents (or rules) → proposals; backup every 30 min |
| `ai/trace.py` | Decision trace: `ai_runs` + ordered `ai_steps` (route, thought, read, proposal, verify, revise, decision, answer, mode, error); SHA-256 of a run with proposals is stored in the hash-chained log; `check()` recomputes it |

**Autonomy policy.** `manual`: nothing runs without a human. `assisted`: low-risk actions run when both verifiers
approve. `auto` (demo default): low- and medium-risk actions run when both verifiers approve; high risk (opening a
site) always waits. One rejection or an "uncertain" verdict → waits for a human; two rejections → rejected. With
no verifier reachable, only deterministic rule proposals may run (same risk limits); model proposals wait.

**Plans.** Pending proposals are grouped by `run_id` (one request). `POST /plans/{run_id}/approve` executes the
ticked ids in creation order (guard re-run for each) and rejects the unticked ones; `POST /plans/{run_id}/reject`
rejects all. A request may create at most `MAX_PROPOSALS_PER_RUN` proposals (autopilot: 3×); further write calls
return an error to the agent asking it to combine needs.

**Decision rules (codes stored in the trace):** `dr_guard` blocked by code rules · `dr_both_reject` · `dr_doubt`
(one reject or uncertain → human) · `dr_verified` (2 approvals, risk allowed → executed) · `dr_risk_needs_human` ·
`dr_rules_offline` (rule-planner proposal, no models) · `dr_one_verifier` · `dr_no_verifiers` (model proposal,
no verifier answered → human).

**Risk levels:** low — notifications, status updates. Medium — task and shift assignments, swaps, relief orders,
reservations, new tasks, trainings, occupancy transcription. High — opening a shelter site.

**What agents cannot do:** grant skills, verify certificates, mark training results, record transfers, deliveries,
refuels, consumption or check-outs, or see contact and health data. Occupancy can be recorded by an agent only
from a number the human wrote in the same message (checked in code).

## Offline behaviour

| Lost | What still works |
|---|---|
| Internet | Web app on the laptop, phones over local Wi-Fi/router, map (PSP snapshot + outline), all records, reports, ACP agent; models fall back to the next provider in the chain |
| All models | Rule mode: computed situation answers, autopilot with the deterministic planner, all guards, reports with the deterministic summary |
| Laptop power | Versioned backups in `data/backups` (copy to a USB stick); the database is a single file |

## Extending

- New tool: add a function with `@tool(...)` (read) or `_w(...)` (write: guard, describe, facts) in `ai/tools.py`
  and list its domain; agents see it automatically.
- New agent: add an entry to `AGENTS` in `ai/agents.py` with domains and a persona.
- New provider: add a preset to `PROVIDERS` in `ai/llm.py` (any OpenAI-compatible endpoint works via `custom`).
- New language: add a fifth element to every entry in `i18n.py` / `i18n_ui.py` (the test enforces completeness).

## Security and privacy notes (MVP)

PIN login with salted PBKDF2 hashes and HTTP-only session cookies; role checks in every service call; special-
category health data visible only to the person and staff and never sent to models. Not done yet (see FUTURE.md):
HTTPS on the LAN, CSRF tokens, encryption at rest, session expiry policy, audit of reads. `LACZNIK_DEMO=1` enables
a role switcher without PIN for demos; set it to 0 for real use.

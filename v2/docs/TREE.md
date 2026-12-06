# Łącznik v2 decision tree

This file is the single source of truth for v2. Code (`recipes.py`, `autopilot.py`), prompts (`ai/prompts/`) and
tests (`tests/test_tree.py`) follow it. Change this file first, then the code.

Status: 2026-12-06, Jakub's answers to Q1–Q24 and to the four follow-up proposals applied. Items marked **(proposal)** are Claude's suggestions that
still need a yes.

## 1. Rules above the tree

1. **The prompter wins.** A supervisor's explicit command is carried out. The tree adds the mandatory sub-steps,
   warnings and suggestions; it does not block. (Q3)
   - **Big changes warn first and suggest a safer alternative.** Example: "delete the incident" → warning plus the
     suggestion "close it instead". The supervisor can repeat with **force** ("force", "wymuś", a Force button) and it
     runs. Big changes (Jakub, 6 Dec; thresholds are settings):
     - removing more than `big_release_share` (70 %) of a project's volunteers in one command;
     - assigning someone with `big_assign_hours` (12 h) or more worked in the last 24 h;
     - cancelling (closing) or deleting a project;
     - assigning someone without the skill the task needs.
     In assisted mode a big change also waits in Approvals; in manual mode everything does anyway.
   - Rule-breaking assignments (fatigue over limits) are allowed with a warning (section 7).
2. **Recipes are the reference.** The model may call atomic tools too, but every tool's description names the recipe
   that covers the usual goal, and the router prefers recipes. Atomic tools enforce their own preconditions, so a
   wrong order fails safely instead of corrupting data (for example `person_set_duty(off)` refuses while the person
   still has an active assignment). (Q15)
3. **Rules are settings with presets.** Fatigue limits live in the `settings` table, edited in Settings → Fatigue
   rules. Presets: flood, fire, earthquake, accident, derailment, refugees (section 8). (Q6)
4. **Three autonomy modes** (Settings, one switch, per installation). (Q4)

   | Mode | Supervisor command | Autopilot tree | Risky actions |
   |---|---|---|---|
   | **Autopilot** | runs | runs on its own | run, logged, supervisors notified |
   | **Assisted** | runs | low/medium risk runs; high risk → Approvals | Approvals |
   | **Manual** | runs | only suggests: everything → Approvals | Approvals |

   Risk per recipe is in section 3's table. Because autopilot acts alone, every branch below lists its edge cases.
5. **Who may do what.**
   - Supervisor: everything.
   - Volunteer: their own updates (section 5) and reports. Asking to change someone else → refusal naming who can.

## 2. Entry: every request

```
request (text or voice)
  └─ speech to text (voice only, whisper.cpp)          ai/speech.py
  └─ router prompt P1: translate + classify            ai/prompts/router.{pl,en}.md
       ├─ question      → read tools → answer prompt P5 (user's language)
       ├─ goal          → slot filler P2 → code resolves names → recipe → reply
       ├─ big_goal      → planner/verifier loop (section 9)
       ├─ volunteer_report → section 5
       ├─ unclear       → one short question, nothing changes
       └─ forbidden     → refusal naming who can do it
```

- Names that match nobody or several records → one short question, nothing changes. Item and place names are
  matched loosely (Polish endings: "szkoły" finds "Szkoła Podstawowa nr 2"); unknown ones are created (section 6).
- Force never comes from the model's arguments: only from the person's own word ("wymuś", "force") or an approval.
- No model at all (cloud and local down): commands are not guessed, the person uses the forms; volunteer reports are
  kept as plain info notes.
- Logs and internal text: English. Prompts: Polish and English versions. UI: Polish, English, Ukrainian. (Q18, Q2)

## 3. Recipes

Each recipe is one Python function in `recipes.py`, runs in one transaction, logs one line per step, and returns
`{done: [...], warnings: [...], suggestions: [...]}`. Suggestions are shown to the supervisor and kept in the log.

| Recipe | Risk | Notes |
|---|---|---|
| release | medium (high if > 3 people) | always releases |
| replace | medium | |
| assign_to_task | low (medium when forced over limits) | |
| onboard_volunteer | low | |
| open_incident | medium | |
| close_incident | high | |
| delete_incident | high, needs force | suggests close |
| change_stock / transfer_stock | low (medium above 25 % of the stock) | |
| asset changes | low | |
| update_victims | low | |
| complete_task | medium | releases people |

### 3.1 release(person)

1. `unassign` the person from every active assignment.
2. `person_set_duty(resting)` for at least `min_rest_h` (1 h); then they are available again, subject to the 24 h
   limit. (Q7)
3. For each task the person left: **find a replacement** (3.10).
   - eligible found → `assign` + `person_set_duty(on)`;
   - none eligible → task `unattended`, warning "nobody available for <task>", and suggestions: recruit people with
     <skill>, or call these people (already fatigued, least hours first). (Q9)
4. The person is released in every case.

Edge cases: person not on duty → nothing to release, say so. Person is the only lead of a task → the replacement
becomes lead. Person is the incident lead → warning, the other supervisor becomes lead, or none.

### 3.2 replace(person_out, task?, person_in?)

1. `task` not given: person_out has one active task → that one; several → ask which (all, if the request says all).
2. person_in named → check limits; over a limit → do it with a warning, then suggest recruiting people with the
   skills most short in this incident (section 7.3). (Q8)
3. person_in not named → find a replacement. None eligible → **release person_out anyway**, warn that nobody covers
   the task, suggest recruiting and/or calling fatigued volunteers least-worked first. (Q9)
4. `unassign(person_out, task)` → `assign(person_in, task)` → `person_set_duty(person_in, on)`.
5. person_out has no other active task → `person_set_duty(person_out, resting)` (3.1 step 2).

### 3.3 assign_to_task(person, task, force?)

1. Fatigue at start + projected to the task's end (or the rotation length, section 4):
   - projected ≤ `assign_max` (90 %) → assign;
   - above → refuse with the reason unless the request is a supervisor's explicit command or force → then assign
     with a warning and suggestions (recruit, or less-worked volunteers even if also tired). (Q14)
2. `person_set_duty(on)` if off → `assign`. Task reaches headcount → `staffed`.

### 3.4 onboard_volunteer(name, phone?)

Minimum: a name, and a phone if there is one. Everything else (blood type, emergency contact, languages, skills,
special needs such as allergies) goes into the **profile completion list** (section 6). New people start available,
off duty. (Q10)

### 3.5 open_incident(name, type, location, tasks?, volunteers_needed?)

`incident_create` (type picks the fatigue preset suggestion, section 8) → requester becomes lead → optional tasks →
optional call for N volunteers.

### 3.6 close_incident(incident) and delete_incident(incident, force)

- Close: release every member without replacements → close open tasks → incident `closed`. High risk.
- Delete: always warns and suggests close; runs only with force; the log keeps the record (hash chain). (Q3)

### 3.7 change_stock(item, qty, place) and transfer_stock(item, qty, from, to)

- Unknown item or place → **create it** with what is known and add the missing details to the completion list. (Q11)
- Quantity never below zero; asking for more than there is → refuse with the current amount.
- Transfer: `stock_adjust(from, -qty)` then `stock_adjust(to, +qty)`.
- Below the item's minimum → warning.

### 3.8 asset changes

Add, remove, move, set status (for example generator fuel level). Same pattern as stock.

### 3.9 update_victims(incident, category, count or names)

Victims are an information field on the incident page and summary, not a page. Categories: injured, hospitalized,
missing (plus a free note). Changes are logged; a rise in missing raises an alert. (Q12)

### 3.10 find a replacement (shared step)

1. **Eligible:** active, not on another task, not resting (or rest over), has the task's skill if any, projected
   fatigue ≤ `assign_max` at the end of one **stint**. A stint ends at the task's expected end, but never later than
   `rotation_h`; the default rotation is the time a fresh person reaches `assign_max` (8 h × 90 % = 7.2 h), so a long
   task is covered by rotating people, never by one person working past the limits.
2. **Rank:** fewest hours in the last 24 h, then highest skill level, then speaks the task's language.
3. Nobody eligible → return "none" plus a **fallback list**: people who fail only on fatigue, least hours worked
   first, so even when everyone is over 12 h the least-worked person is called first. (Q9, Q14)

## 4. Tasks: three types and time frames (Q22, Q23, Q24)

Every task gets a type when created (the model suggests it from the title; the supervisor can change it) and an
optional best-guess estimate, stored as `expected_end`.

| Type | Examples | At expected end | On autopilot when nobody answers |
|---|---|---|---|
| **Continuous** (`ongoing`) | medical point, field kitchen, shelter reception | check card: still needed? | auto-extended by the estimate, again and again; people rotate (below) |
| **One-off** (`job`) | transport a load, set up a tent, deliver blankets | check card: finished? | not extended: marked `overdue`, reminder after `task_grace_min` |
| **Wind-down** (`taper`) | search an area, sort donations, sandbagging | check card: finished? | releases one person every `taper_step_min` (most fatigued first) until nobody is left, then the task is closed as "wound down, not confirmed" |

- **Check card** goes to the incident's supervisors at the initially set time frame (Q23): Finished / Extend
  (+1 h, +3 h, custom) / Still needed, no estimate.
- **Rotation first, shifts as fallback (Jakub, 6 Dec).** An ongoing task has an optional `rotation_h` (default:
  `max_continuous_h`). Before someone reaches it, the autopilot hands over to an eligible, qualified replacement
  (3.10). When nobody eligible and qualified is available, the task falls back to **shift mode**: the people on it
  keep working up to the fatigue limits, and the crisis rotation (7.2) takes over once they reach 100 %. One-off and
  wind-down tasks have no rotation: their estimate is the plan.
- Finished → task `done` → unassign everyone → people with no other task go resting (3.1 step 2).
- Actual durations are logged so the assistant can suggest estimates for similar tasks later.

## 5. Volunteer updates (Q5, Q20)

Volunteers keep a "My duty" page: start/end shift, their tasks with details, "I'm tired" (1–5), "I'm injured",
report a victim, request stock, and a free text report.

| Update | What happens |
|---|---|
| start / end shift | `person_set_duty`; end = release (3.1) of that person, with replacement search |
| tired 1–5 | stored, counts in fatigue; 4–5 → supervisor notified |
| injured | release (3.1) + critical alert to supervisors |
| victim report | `update_victims` as a pending item for the supervisor (assisted/manual) or applied (autopilot) |
| stock request | approval item for the supervisor with item, quantity, place |
| free text report | the model summarises it (P6) and classifies importance |

Free text reports by importance:

- **info** → added to the incident's status notes, no approval;
- **action** → a suggested task or update in Approvals, with a one-paragraph summary and the original text;
- **urgent** (injury, danger, missing person) → critical alert plus the suggested action.

## 6. Completion list (grouped reminders) (Q10, Q11)

Missing details (person profile fields, new item units or minimums, new places' locations) are collected, not
turned into one task each. Every `completion_every_h` (12 h) the autopilot creates **one** task per incident
"Complete missing information" listing everything outstanding, and closes the previous one if it is still open, so
there is never more than one.

## 7. Fatigue

### 7.1 Score and thresholds (Q7, Q13, Q14)

Fatigue % = 100 × max(hours_24h / max_hours_24h, continuous_h / max_continuous_h, (self − 1) / 4).
Defaults: `max_hours_24h` 12, `max_continuous_h` 8, a pause of `break_min_h` 1 h resets continuous time.

| Fatigue | What happens |
|---|---|
| < 80 % | nothing |
| ≥ 80 % (`fatigue_warn`) | warning to supervisors, once per person per duty |
| > 90 % (`assign_max`) | no new assignment without an explicit command or force |
| ≥ 100 % (`fatigue_release`) | alert; **autopilot mode only:** automatic release (3.1) with replacement search |

### 7.2 Autopilot cycle (every `autopilot_every_min`, no model)

1. Each person on duty: apply 7.1.
2. Continuous tasks: plan rotations that fall due before the next cycle.
3. Task time frames: check cards, overdue, auto-extend, wind-down steps (section 4).
4. Each active incident: share of members ≥ 80 % → at ≥ `exhausted_share` (50 %) and no eligible replacement → one
   alert "staff exhausted" with the recruiting suggestion (7.3).
5. Completion list every 12 h (section 6).

Edge cases the autopilot must handle (tests in `tests/test_autopilot.py`):
- **everyone on a task is ≥ 100 % and nobody can replace them → crisis rotation** (Jakub, 6 Dec): keep at least
  `crisis_min_share` (30 %) of the task's headcount on duty, rounded up, at least 1; release the rest to rest. Who
  stays: least hours in the last 24 h first, random among equals, so the load spreads fairly instead of by luck.
  Every `crisis_rotation_h` (2 h) the people on duty swap with rested ones (forced, since the rested person is still
  over `assign_max`; least hours first). A critical "no staff" alert with the
  recruiting suggestion stays open until the task is staffed normally again;
- a released person is the only one with a skill the task needs → released anyway, task unattended, suggestion to
  recruit that skill;
- a person on two incidents' tasks at once → not allowed by `assign`;
- clock jumps or the app was down for hours → the cycle acts once on the current state, not once per missed cycle;
- the same alert is never raised twice while open (alert key).

### 7.3 Recruiting suggestion

When a warning says nobody is available, the suggestion names the skills most short in the incident:
(people needed by open tasks with that skill) − (eligible people with that skill), largest first.

## 8. Fatigue presets (Q6) (values accepted by Jakub, 6 Dec)

A preset is a named set of the fatigue values from section 10, applied when an incident of that type opens (the
supervisor confirms, and can edit any value afterwards). The proposal changes only what the work demands:
fire support is hot and heavy, so shorter non-stop work and an earlier warning; flood, earthquake and derailment
are heavy physical work, so 6 h non-stop instead of 8; accident and refugee reception keep the defaults.

| Preset | max 24 h | max continuous | min rest | warn / assign max / release |
|---|---|---|---|---|
| default | 12 | 8 | 1 | 80 / 90 / 100 |
| flood | 12 | 6 | 1 | 80 / 90 / 100 |
| fire | 10 | 4 | 1 | 75 / 85 / 100 |
| earthquake | 12 | 6 | 1 | 80 / 90 / 100 |
| accident | 12 | 8 | 1 | 80 / 90 / 100 |
| derailment | 12 | 6 | 1 | 80 / 90 / 100 |
| refugees | 12 | 8 | 1 | 80 / 90 / 100 |

Opening an incident suggests the preset of its type; applying it changes the settings (logged). Every value stays
editable afterwards on Settings → Decision tree, under the fatigue branches; the page shows the preset's value next
to an edited one (`v2/settings_tree.py`). Changes are range-checked and must keep warn ≤ assign max ≤ release and
max continuous ≤ max 24 h.

## 9. Big goals: planner and verifier

1. Code builds a snapshot (names only, no contact or health data).
2. Planner (P3) returns ordered recipe calls with a reason each.
3. Code dry-runs every step on an in-memory copy of the database, in order, so a step can use what an earlier
   step created; the verifier sees what each step did. A step that is a big change is marked and the plan always
   waits for approval.
4. Verifier (P4, other model family) judges each step against the goal: ok / change / remove, plus missing steps.
5. Planner revises. Steps 3–5 at most 2 rounds (Q16); still disagreeing → the supervisor sees the objections.
6. The plan follows the autonomy mode (rule 4); in assisted and manual it waits in Approvals.
7. Offline: the same local model may act as verifier (Q17). No model: big goals are unavailable.

## 10. Settings keys

`max_hours_24h` 12 · `max_continuous_h` 8 · `break_min_h` 1 · `min_rest_h` 1 · `fatigue_warn` 80 · `assign_max` 90 ·
`fatigue_release` 100 · `self_report` on · `exhausted_share` 0.5 · `task_grace_min` 30 · `taper_step_min` 30 ·
`completion_every_h` 12 · `autopilot_every_min` 5 · `autonomy` autopilot|assisted|manual · `preset` default ·
`cloud_off` 0 · `big_release_share` 0.7 · `big_assign_hours` 12 · `crisis_min_share` 0.3 · `crisis_rotation_h` 2.

## 10a. Editable decision tree in Settings (Jakub, 6 Dec)

Settings → Decision tree shows this tree as a diagram. Each branch shows its variables from section 10 with their
current values, and a supervisor can change them in place (number fields with allowed ranges, the autonomy switch,
the preset picker). Each change is logged with old and new value; "Reset to preset" restores the preset's values.
The tree's structure (which steps run in which order) stays in code; only the variables are editable, so a typo in
the portal can never skip a mandatory step such as unassigning before off duty.

## 11. Scope kept from v1 (Q1, Q2, Q19)

Kept: MCP server, hash-chained log, UI in Polish, English and Ukrainian, organization and people, speech through
whisper.cpp (cloud first when online). Brought back on 6 Dec: the ACP agent for JetBrains Air (over the v2 router),
the floating assistant, the PSP shelter dataset for all of Poland (87,806 points), and the project report (PDF + CSV,
an AI summary whose sentences must cite real log entries).
Dropped: certificates, 4th language (Russian). Postponed: trainings.

# What the assistant can do: actions, read tools, write tools

*Generated from the code by `python -m lacznik tools-doc` — do not edit by hand.*

The language model never calls these tools and never sees an id. It reads the message and fills in **actions**
with names (the first table): `person`, `shift`, `skill`, `location`… Code then resolves the names, lets the
**decision models** fill the slots marked `*` (the best eligible person, the person's shift, the warehouse and the
quantity), writes the reason, and turns each action into a **proposal** of the write tool with the same name.
Nothing changes until a proposal passes the code guard, the verifier model and the autonomy policy
(see [ARCHITECTURE.md](ARCHITECTURE.md) and [AI_MODES.md](AI_MODES.md)). Questions are answered from the **read
tools**, run by code for the topics the model names.

* **Risk** decides what the autopilot may run by itself: low and medium yes, high always waits for a supervisor.
* **On behalf** tools record a fact or decision only a person can give (a new person joins, a delivery arrived,
  someone passed a training or went home, an incident is over). They are allowed only when a **supervisor asks in
  the chat or the IDE**, never from the autopilot, and they run in that supervisor's name.
* Health data (blood type, allergies) is never accepted by any tool; tools never show contact or health data.


## Actions the model fills in (40)

`slot?` optional · `slot*` chosen by a decision model when the message does not name it · entity slots take names, resolved by code.

| Action | Slots | Meaning |
|---|---|---|
| `assign_task` | task=name, person?*=name | assigning a task to a person |
| `create_task` | title, description?, severity=N, people_affected?=N, vulnerable?=true|false, skill?=name, site?=name, language?, incident?=name, place? | a new task (need, job to do) |
| `assign_shift` | shift=name, person?*=name | putting a person on a shift that has missing places |
| `swap_shift` | shift?*=name, from_person=name, to_person?*=name | replacing a person on a shift with another (e.g. fatigue limits) |
| `relieve_person` | person=name, replacement?*=name | ordering a tired person off duty, optionally with a replacement for their current shift |
| `call_out_volunteers` | title, count=N, location?, skill?=name, starts_in_hours?=N, duration_h?=N, site?=name, language?, incident?=name | calling out N people for an incident: creates a shift and fills it with the best ELIGIBLE people (skills, fatigue limits checked by code), notifies them, reports any shortfall |
| `notify_people` | people=[names], title, message, level?=info|warning|critical | sending a short in-app notification to specific people (their phones on the local network) |
| `reserve_stock` | item=name, qty?*=N, warehouse?*=name, site=name, priority?*=N, needed_in_hours?=N | reserving warehouse stock for a site (a plan; the physical transfer is confirmed by staff) |
| `add_status_update` | text, level?=info|warning|critical | a short project status update (marked as AI-written) |
| `schedule_training` | skill?=name, title?, starts_in_hours?=N, duration_h?=N, capacity?=N, instructor?=name, location? | a training: one a supervisor asks for, or a short one to close a skill gap (e.g. no eligible first-aid people) |
| `record_occupancy` | site=name, occupancy=N, vulnerable?=N, note? | recording a site's occupancy that a human just reported in this conversation |
| `activate_shelter` | shelter, capacity=N, team?=name, name? | opening an official PSP refuge point as a project site (capacity must be stated; PSP data has none) |
| `open_incident` | name, location, description?, severity=N, people_affected?=N, missing_unconfirmed?=N, vulnerable?=true|false, volunteers_needed?=N, skill?=name, duration_h?=N, supplies?=[text], supervisors?=[names] | opening a NEW incident as its own project, in one step: project + supervisors, the incident task, one supply-delivery task listing every requested item, and a volunteer call-out (only eligible, rested |
| `create_person` | full_name, role?=volunteer|supervisor, team?=name, languages?, driving_license?, phone?, email?, address?, emergency_name?, emergency_phone?, skills?=[{skill, level}], status?=available|unavailable | onboarding a new person (volunteer or supervisor) the supervisor describes: name, team, languages, driving licence, skills they have, contact details |
| `update_person` | person=name, full_name?, languages?, driving_license?, phone?, email?, address?, emergency_name?, emergency_phone?, team?, role?=volunteer|supervisor, status?=available|off|unavailable, active?=true|false | changing a person's record as the supervisor says: contact details, languages, team, role, driving licence, availability status (available/off/unavailable) or deactivation |
| `grant_skill` | person=name, skill=name, level?=N, expires_on? | granting a skill (level 1-3, optional expiry) that the supervisor confirms the person has |
| `revoke_skill` | person=name, skill=name | removing a skill from a person, as the supervisor says |
| `verify_certificate` | certificate=name, approve=true|false, note? | accepting or rejecting a pending certificate after the supervisor checked it (accepting grants the linked skill until the certificate expires) |
| `record_attendance` | person=name, action=check_in|check_out|no_show, shift?=name | recording, for a volunteer without a phone, what the supervisor reports: check_in (started), check_out (went home / off duty) or no_show (did not come: removed from the shift so it can be refilled) |
| `create_skill` | name, category?=medical|transport|technical|care|field|comms|general, description? | adding a skill to the catalog when the supervisor needs one that does not exist (e.g. digging, chainsaw, sign language); trainings and people can then use it |
| `enroll_training` | training=name, people=[names] | enrolling people in a training |
| `record_training_result` | training=name, person=name, result=passed|failed|absent | recording a training result the supervisor reports (passed grants the training's skill) |
| `update_task_status` | task=name, status=open|in_progress|done|cancelled, note? | changing a task's status as the supervisor reports: in_progress, done, cancelled or open |
| `create_shift` | title, starts_in_hours?=N, duration_h?=N, headcount?=N, skill?=name, site?=name, language?, incident?=name, place? | creating a shift (the autopilot then fills it with eligible volunteers) |
| `unassign_shift` | shift?*=name, person=name | removing a person from a shift (the decision tree refills the place) |
| `update_site` | site=name, capacity?=N, status?=open|full|closed, manager?=name, power?, heating?, name? | updating a shelter site as the supervisor reports: capacity, status (open/full/closed), manager, power or heating state, name |
| `manage_supervisors` | person=name, action=add|remove, incident?=name | adding or removing a supervisor of an incident/project |
| `close_incident` | incident=name | closing an incident (project) the supervisor says is over; it leaves the autopilot |
| `add_log_note` | text, channel?=radio|phone|in_person|message|note | writing a communication-log entry the supervisor dictates (e.g. a radio message received) |
| `set_autopilot` | on=true|false | switching the autopilot on (AI acts by itself within the rules) or off (manual: every AI action waits for a supervisor), as the supervisor asks |
| `receive_stock` | item=name, qty=N, location=name, expires_on?, lot_code? | recording a delivery or donation that arrived (item, quantity, where, optional expiry/lot) |
| `transfer_stock` | item=name, qty=N, from_location=name, to_location=name | recording stock that was physically moved between locations |
| `consume_stock` | item=name, site=name, qty=N | recording supplies used or handed out at a site |
| `settle_reservation` | reservation=name, action=fulfill|cancel | marking a reservation as delivered (fulfill: stock moves to the site) or cancelling it |
| `dispose_lot` | lot=name | disposing of a stock lot (expired or damaged), as the supervisor reports |
| `update_asset` | asset=name, action=refuel|move, location=name, liters?=N, status? | recording, as the supervisor reports, that an asset was refuelled (liters taken from 'location') or moved to 'location' (optionally with a new status) |
| `fill_shifts` (macro) | shift?=name | fill the missing places of a shift (or of every short shift if no shift is named) with the best eligible volunteers; the system chooses who |
| `staffing_review` (macro) | — | fix fatigue-limit problems and short shifts by the staffing decision tree (relieve, swap, fill, ask for volunteers); the system chooses who |
| `supply_review` (macro) | — | reserve life-critical supplies for sites that have less than 24 hours left; the system chooses quantities and warehouses |
| `confirm` (macro) | answer=yes|no | the user accepts (yes) or declines (no) what the assistant just suggested or asked to approve in this chat |

## Read tools (22)

| Tool | Used by | Returns | Parameters |
|---|---|---|---|
| `allocation_plan` | logistics | If warehouse stock cannot cover every active reservation of an item, who gets it first (priority, share of vulnerable people, deadline). | **item_id** (integer), **warehouse_id** (integer) |
| `assets_status` | logistics | Assets (generators, vehicles, radios, heaters): status, location, fuel now and runtime left. | — |
| `catalog` | all | Ids and names you need for other tools: teams (with cluster), skill codes, items (unit, category), warehouses, open sites, active trainings. | — |
| `expiring_stock` | logistics | Stock lots that are expired or expire soon (FEFO picking uses the earliest first). | days (integer) |
| `fatigue_board` | people | Everyone who works shifts, most tired first: fatigue score now, hours in 24 h, continuous hours, and projected fatigue at the end of their next shift. | — |
| `find_shelters` | operations | Official PSP refuge points (gdziesieukryc.pl data) near a site or coordinates. PSP data has no capacity; 'Na żądanie' means access is not guaranteed. | near_site_id (integer), lat (number), lon (number), radius_km (number), availability (Całodobowa \| Określone godziny \| Na żądanie) |
| `forecast` | logistics, reports | Hours of supply left per site and item: burn rate = max(modelled from occupancy, measured from the last 24 h), incoming reservations, quantity missing for the next 24 h. | site_id (integer) |
| `list_people` | people | List staff and volunteers (redacted: no contact or health data) with skills, languages, status and current fatigue score 0-100. | role (supervisor \| volunteer), skill (string), status (available \| on_shift \| off \| unavailable) |
| `list_projects` | all | Active incidents (each incident is its own project): id, name, place, supervisors, open tasks. Check this before opening a new incident. | — |
| `list_shifts` | people | Shifts in the next hours with required skill, headcount, who is assigned and how many are missing. | hours_ahead (number) |
| `list_sites` | operations, logistics, reports | Open shelter sites of the project: occupancy, capacity, vulnerable people, power, team, and the most urgent supply forecast per site. | — |
| `list_tasks` | operations, reports | Tasks with computed priority (higher = more urgent), status, assignee, required skill and site. | status (open \| assigned \| in_progress \| done \| cancelled), open_only (boolean) |
| `list_trainings` | people | Planned and past trainings, the skill each grants and enrolment counts. | — |
| `pending_certificates` | people | Certificates waiting for a supervisor's verification (id, person, title, linked skill). | — |
| `person_profile` | people | One person's redacted profile: skills with expiry, certificates status, fatigue details, upcoming shifts and open tasks. | **person_id** (integer) |
| `project_log` | reports, operations | Project log entries (id, time, kind, actor, text). Kinds: comm, status, task, people, resource, shelter, training, ai. Cite entries as [#id]. | since_hours (number), kinds (array), limit (integer) |
| `reservations_list` | logistics | Active stock reservations (id, item, quantity, from, to, priority, needed by). | — |
| `shift_candidates` | people | Ranked candidates for a shift with eligibility. Ineligible candidates list the violated limits (no_skill, overlap, hours_24h, continuous, fatigue_red, unavailable). | **shift_id** (integer) |
| `situation` | all | Current situation computed by the system: counts, alerts (fatigue, stock, expiry, generators, urgent tasks, shelter occupancy), limits. Call this first. | — |
| `stock_lots` | logistics | Stock lots at one location with ids and expiry dates (needed to dispose of an expired lot). | **location** (string) |
| `stock_status` | logistics | Stock per location: usable on hand, expired, reserved, available, nearest expiry. Location like 'warehouse:1' or 'site:2'; omit for every location. | location (string) |
| `task_candidates` | people, operations | Ranked candidates for a task (skill, fatigue, workload, language). | **task_id** (integer) |

## Write tools (36) — every call becomes a proposal

| Tool | Used by | Risk | On behalf | Who may ask | What it proposes | Parameters (**required**) |
|---|---|---|---|---|---|---|
| `activate_shelter` | operations | high |  | supervisor | opening an official PSP refuge point as a project site (capacity must be stated; PSP data has none). Always needs human approval. | **shelter_id** (string), **capacity** (integer), team_id (integer), name (string) |
| `add_log_note` | operations, reports | low | yes | supervisor in chat/IDE | writing a communication-log entry the supervisor dictates (e.g. a radio message received). | **text** (string), channel (radio \| phone \| in_person \| message \| note) |
| `add_status_update` | operations, reports | low |  | supervisor | a short project status update (marked as AI-written). Only facts from tools. | **text** (string), level (info \| warning \| critical) |
| `assign_shift` | people | medium |  | supervisor | putting a person on a shift that has missing places. | **shift_id** (integer), **person_id** (integer) |
| `assign_task` | operations, people | medium |  | supervisor | assigning a task to a person. Verified before it happens. | **task_id** (integer), **person_id** (integer) |
| `call_out_volunteers` | people, operations | medium |  | supervisor | calling out N people for an incident: creates a shift and fills it with the best ELIGIBLE people (skills, fatigue limits checked by code), notifies them, reports any shortfall. Use when the user asks for a number of volunteers/people. | **title** (string), **count** (integer), location (string), skill_code (string), starts_in_hours (number), duration_h (number), site_id (integer), language (string), project_id (integer) |
| `close_incident` | operations | medium | yes | supervisor in chat/IDE | closing an incident (project) the supervisor says is over; it leaves the autopilot. | **project_id** (integer) |
| `consume_stock` | logistics | medium | yes | supervisor in chat/IDE | recording supplies used or handed out at a site. | **item_id** (integer), **site_id** (integer), **qty** (number) |
| `create_person` | people | medium | yes | supervisor in chat/IDE | onboarding a new person (volunteer or supervisor) the supervisor describes: name, team, languages, driving licence, skills they have, contact details. Never health data (blood type, allergies): those go in the person's form. | **full_name** (string), role (volunteer \| supervisor), team (string), languages (string), driving_license (string), phone (string), email (string), address (string), emergency_name (string), emergency_phone (string), skills (array), status (available \| unavailable) |
| `create_shift` | people, operations | medium |  | supervisor | creating a shift (the autopilot then fills it with eligible volunteers). | **title** (string), starts_in_hours (number), duration_h (number), headcount (integer), skill_code (string), site_id (integer), language (string), project_id (integer) |
| `create_skill` | people | medium | yes | supervisor in chat/IDE | adding a skill to the catalog when the supervisor needs one that does not exist (e.g. digging, chainsaw, sign language); trainings and people can then use it. | **name** (string), category (medical \| transport \| technical \| care \| field \| comms \| general), description (string) |
| `create_task` | operations, logistics | medium |  | volunteer | a new task (need, job to do). Not for duplicates of open tasks. | **title** (string), description (string), **severity** (integer), people_affected (integer), vulnerable (boolean), required_skill (string), site_id (integer), language (string), project_id (integer) |
| `dispose_lot` | logistics | medium | yes | supervisor in chat/IDE | disposing of a stock lot (expired or damaged), as the supervisor reports. | **lot_id** (integer) |
| `enroll_training` | people | low |  | supervisor | enrolling people in a training (ids from list_trainings / list_people). | **training_id** (integer), **person_ids** (array) |
| `grant_skill` | people | medium | yes | supervisor in chat/IDE | granting a skill (level 1-3, optional expiry) that the supervisor confirms the person has. | **person_id** (integer), **skill_code** (string), level (integer), expires_on (string) |
| `manage_supervisors` | operations | medium | yes | supervisor in chat/IDE | adding or removing a supervisor of an incident/project. | **person_id** (integer), **action** (add \| remove), project_id (integer) |
| `notify_people` | all | low |  | supervisor | sending a short in-app notification to specific people (their phones on the local network). | **person_ids** (array), **title** (string), **message** (string), level (info \| warning \| critical) |
| `open_incident` | operations | medium |  | volunteer | opening a NEW incident as its own project, in one step: project + supervisors, the incident task, one supply-delivery task listing every requested item, and a volunteer call-out (only eligible, rested people). Use for an incident at a place that has no active project (check list_projects). Do not also call create_task or call_out_volunteers for the same incident. | **name** (string), **location** (string), description (string), **severity** (integer), people_affected (integer), missing_unconfirmed (integer), vulnerable (boolean), volunteers_needed (integer), skill_code (string), duration_h (number), supplies (array), supervisor_ids (array) |
| `receive_stock` | logistics | medium | yes | supervisor in chat/IDE | recording a delivery or donation that arrived (item, quantity, where, optional expiry/lot). | **item_id** (integer), **qty** (number), **location** (string), expires_on (string), lot_code (string) |
| `record_attendance` | people | medium | yes | supervisor in chat/IDE | recording, for a volunteer without a phone, what the supervisor reports: check_in (started), check_out (went home / off duty) or no_show (did not come: removed from the shift so it can be refilled). | **person_id** (integer), **action** (check_in \| check_out \| no_show), shift_id (integer) |
| `record_occupancy` | operations | medium |  | volunteer | recording a site's occupancy that a human just reported in this conversation. | **site_id** (integer), **occupancy** (integer), vulnerable (integer), note (string) |
| `record_training_result` | people | medium | yes | supervisor in chat/IDE | recording a training result the supervisor reports (passed grants the training's skill). | **training_id** (integer), **person_id** (integer), **result** (passed \| failed \| absent) |
| `relieve_person` | people | medium |  | supervisor | ordering a tired person off duty, optionally with a replacement for their current shift. | **person_id** (integer), replacement_person_id (integer) |
| `reserve_stock` | logistics | medium |  | supervisor | reserving warehouse stock for a site (a plan; the physical transfer is confirmed by staff). | **item_id** (integer), **qty** (number), **warehouse_id** (integer), **site_id** (integer), **priority** (integer), needed_in_hours (number) |
| `revoke_skill` | people | medium | yes | supervisor in chat/IDE | removing a skill from a person, as the supervisor says. | **person_id** (integer), **skill_code** (string) |
| `schedule_training` | people | medium |  | supervisor | a training: one a supervisor asks for, or a short one to close a skill gap (e.g. no eligible first-aid people). Passing grants its skill, if it has one. Staff later marks who passed. | skill_code (string), title (string), starts_in_hours (number), duration_h (number), capacity (integer), instructor_id (integer), location (string) |
| `set_autopilot` | operations | medium | yes | supervisor in chat/IDE | switching the autopilot on (AI acts by itself within the rules) or off (manual: every AI action waits for a supervisor), as the supervisor asks. | **on** (boolean) |
| `settle_reservation` | logistics | medium | yes | supervisor in chat/IDE | marking a reservation as delivered (fulfill: stock moves to the site) or cancelling it. | **reservation_id** (integer), **action** (fulfill \| cancel) |
| `swap_shift` | people | medium |  | supervisor | replacing a person on a shift with another (e.g. fatigue limits). Notifies both and staff. | **shift_id** (integer), **from_person_id** (integer), **to_person_id** (integer) |
| `transfer_stock` | logistics | medium | yes | supervisor in chat/IDE | recording stock that was physically moved between locations. | **item_id** (integer), **qty** (number), **from_location** (string), **to_location** (string) |
| `unassign_shift` | people | medium |  | supervisor | removing a person from a shift (the decision tree refills the place). | **shift_id** (integer), **person_id** (integer) |
| `update_asset` | logistics | medium | yes | supervisor in chat/IDE | recording, as the supervisor reports, that an asset was refuelled (liters taken from 'location') or moved to 'location' (optionally with a new status). | **asset_id** (integer), **action** (refuel \| move), **location** (string), liters (number), status (string) |
| `update_person` | people | medium | yes | supervisor in chat/IDE | changing a person's record as the supervisor says: contact details, languages, team, role, driving licence, availability status (available/off/unavailable) or deactivation. No health data. | **person_id** (integer), full_name (string), languages (string), driving_license (string), phone (string), email (string), address (string), emergency_name (string), emergency_phone (string), team (string), role (volunteer \| supervisor), status (available \| off \| unavailable), active (boolean) |
| `update_site` | operations | medium | yes | supervisor in chat/IDE | updating a shelter site as the supervisor reports: capacity, status (open/full/closed), manager, power or heating state, name. | **site_id** (integer), capacity (integer), status (open \| full \| closed), manager_id (integer), power (string), heating (string), name (string) |
| `update_task_status` | operations, logistics | medium | yes | supervisor in chat/IDE | changing a task's status as the supervisor reports: in_progress, done, cancelled or open. | **task_id** (integer), **status** (open \| in_progress \| done \| cancelled), note (string) |
| `verify_certificate` | people | medium | yes | supervisor in chat/IDE | accepting or rejecting a pending certificate after the supervisor checked it (accepting grants the linked skill until the certificate expires). | **certificate_id** (integer), **approve** (boolean), note (string) |

Every write tool also takes a required `reason`: written by code from the decision (who was chosen and why), shown in the decision log (Settings → AI decision log).

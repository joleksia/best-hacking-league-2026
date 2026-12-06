# Core components: where everything important lives

Every core piece of Łącznik, with its exact file and line, how critical it is, why it is built this way, and
what to answer if the jury points at it. Line numbers match the team's working copy on 6 Dec 2026, ~01:30 CET
(branch `dev-esyaman-ai-mvp`, uncommitted work included).

Priority: **[H]** = you must be able to explain it in the pitch or Q&A. **[M]** = know what it does and where
it is. **[L]** = know it exists.

---

## 1. AI system prompts (all four, plus one checker)

There are exactly **four** prompts that talk to a language model. Everything else is code.

| # | Prompt | File:line | Role (model) | Priority |
|---|---|---|---|---|
| 1 | `SYSTEM` — understanding | `lacznik/ai/understand.py:28` | planner (GLM-5.2 → Qwen3 8B local) | [H] |
| 2 | `SYSTEM` — verifier | `lacznik/ai/verify.py:24` | verifier_1 (Qwen, other family) | [H] |
| 3 | `SYSTEM` — answer phrasing | `lacznik/ai/answer.py:29` | planner | [M] |
| 4 | `SYSTEM` — report summary | `lacznik/ai/reporter.py:24` | reporter | [M] |
| 4b | `CHECK` — report sentence checker | `lacznik/ai/reporter.py:31` | verifier | [M] |

### 1.1 Understanding prompt `understand.py:28` [H]
- **What it does:** turns one chat or voice message into JSON:
  `{"language", "kind": act|ask|chat, "actions": [{action, args with NAMES}], "ask": {topics, about}, "reply"}`.
- **What goes into it at runtime** (`understand.py:150` `with_model`):
  - `{actions}` = the action catalog (39 actions, generated from the tool registry by `intents.render_catalog`).
    Slots marked `*` are chosen by the system, not by the model.
  - `{records}` = KNOWN RECORDS (`intents.known_records`, `intents.py:149`): real names of people (max 60),
    shifts (max 30), open tasks (max 30), sites, warehouses, items, skills, active incidents. The model copies these
    labels; it never sees database ids as something to choose.
  - `{memory}` = the last 4 turns of this chat (`pipeline.py:44` `MEMORY_TURNS = 4`).
- **Size:** about 12,800 characters, roughly 3,200 tokens with the demo data (measured).
- **Settings:** `temperature=0.0`, `json_mode=True`, `max_tokens=2500` (`understand.py:162`).
- **Why it is built this way:** the old design (router + tool-calling agents) invented ids, called the wrong agent
  and could not chain "create a person, then give her a skill". Now the model only *reads*. 10 numbered rules in
  the prompt; rule 3 "never invent ids, names or numbers", rule 4 "leave `*` slots empty", rule 7 "never put health
  data in args".
- **Safety net after the model:** `validate()` (`understand.py:93`) drops unknown actions and slots, and records
  them in `dropped` (visible in the decision trace). A number the model writes as an id becomes `"#12"`, which the
  resolver accepts only if the name agrees (`understand.py:115`).
- **Jury line:** "The model fills one form with names it can copy. It cannot choose a person, a quantity or an id."

### 1.2 Verifier prompt `verify.py:24` [H]
- **What it does:** for each planned step, answers one question: *does this step do what the person asked, and do
  the database FACTS support it?* Output: `approve | reject | uncertain` + a reason of max 25 words.
- **Input** (`verify.py:42` `_payload`): the original request, the limits (12 h/24 h, 8 h continuous, fatigue red
  80, stock critical 12 h), and each proposal with its code-written rationale and fresh facts from the database.
- **Why a different model family:** a model judging its own output rates it higher (self-preference bias); two
  families do not share the same blind spots. Planner = GLM (Z.ai), verifier = Qwen (OpenRouter).
- **Honesty point:** offline, the verifier falls back to the same local Qwen3 8B. Call it a "self-check" in that mode.
- **Note:** the docstring still says "verifiers" (plural) and "do not see each other's answers"; only one verifier
  is active since 5 Dec (`VERIFIER_ROLES = ("verifier_1",)`, `verify.py:22`).

### 1.3 Answer prompt `answer.py:29` [M]
- Questions ("who is most tired?") never go to the model as open questions. Code picks the read tools for the
  topics (`facts_for`, `answer.py:35`), runs them, and the model only phrases the FACTS (max 8 lines, no phone
  numbers, no health data).
- **Without a model** it returns `rules.chat_answer` (`rules.py:126`), a generic situation summary. It ignores
  the topic today (see TODO M1).

### 1.4 Report prompts `reporter.py:24` and `reporter.py:31` [M]
- `SYSTEM` writes N short sentences; each must cite 1–3 log entry ids.
- `CHECK` asks a second model whether each sentence follows from the entries it cites.
- See section 6 for the full report pipeline.

---

## 2. AI configuration

| Item | File:line | Priority |
|---|---|---|
| Default model per role (`DEFAULT_CHAINS`) | `lacznik/ai/llm.py:44` | [H] |
| Providers (Z.ai, OpenRouter, Ollama, LM Studio, llama.cpp, custom) | `lacznik/ai/llm.py:26` | [H] |
| Role → env variable (`LLM_PLANNER`, `LLM_VERIFIER_1`, `LLM_REPORTER`) | `lacznik/ai/llm.py:49` | [M] |
| Failover chain builder (`chain`) and offline model append | `lacznik/ai/llm.py:132`, `:122` | [M] |
| One call with failover (`chat`) | `lacznik/ai/llm.py:361` | [M] |
| "No cloud" switch (`set_force_offline`, `sync_cloud_switch`) | `lacznik/ai/llm.py:168`, `:178` | [M] |
| Limits: hours, fatigue, stock, timeouts, autopilot interval | `lacznik/config.py:80–101` | [H] |
| Example settings with comments | `.env.example` | [M] |

### Default models (`llm.py:44`)
```
planner     zai:glm-5.2                     (reads messages, phrases answers)
reporter    zai:glm-5.2                     (report summary)
verifier_1  openrouter:qwen/qwen3.8-27b     (checks plans, checks report sentences)
then        ollama:qwen3:8b                 (local offline step, LLM_OFFLINE_MODEL / LLM_OFFLINE_VERIFIER)
then        deterministic parser            (no model at all; its plans always wait for a human)
```
- **Why one OpenAI-compatible client:** every provider (cloud and local) speaks `POST /chat/completions`, so going
  from cloud to local is a line in `.env`, not a code change. This is the answer to "your demo uses the cloud".
- **Failover:** a model that fails (network, 5xx, 429) is skipped for a while and the next one is tried
  (`llm.py:9`). Cool-down (`llm.py:371–379`): timeout or network error 60 s; HTTP 401/403/404 300 s; any other
  HTTP error (429, 5xx) 30 s.

### Limits (`config.py`) — all env-tunable
| Name | Default | Meaning |
|---|---|---|
| `MAX_HOURS_24H` | 12 h | work hours in any 24 h window |
| `MAX_CONTINUOUS_H` | 8 h | hours without a ≥ 1 h break |
| `FATIGUE_AMBER` / `FATIGUE_RED` | 50 / 80 | fatigue levels |
| `REST_AFTER_H` / `MIN_REST_H` | 6 h / 8 h | a 6 h block requires 8 h rest |
| `SHIFT_LOOKAHEAD_H` | 12 h | autopilot fills shifts starting this soon |
| `STOCK_CRITICAL_H` / `STOCK_LOW_H` | 12 h / 24 h | hours of supply left |
| `EXPIRY_WARN_DAYS` | 7 | expiry warning |
| `GENERATOR_LOW_H` | 6 h | fuel warning |
| `AUTOPILOT_INTERVAL_S` | 300 s | autopilot cycle |
| `LLM_TIMEOUT_S` / `LOCAL_LLM_TIMEOUT_S` | 60 s / 180 s | cloud / local model timeout |
| `MAX_PROPOSALS_PER_RUN` | 20 | steps one message may plan |

**Jury line on the limits:** "Configurable defaults, loosely based on the EU Working Time Directive (11 h rest,
break after 6 h). The directive does not legally cover volunteers; a real deployment tunes them."
(Source of that wording: `services/fatigue.py:8–10`.)

---

## 3. AI tools and interfaces

| Item | File:line | Priority |
|---|---|---|
| Tool registry (`REGISTRY`, `@tool` decorator) | `lacznik/ai/tools.py:71`, `:74` | [H] |
| 22 read tools + core write tools + guards (`_g_*`) | `lacznik/ai/tools.py` (971 lines) | [M] |
| More write tools (people, trainings, "on behalf") | `lacznik/ai/tools_admin.py` (772 lines) | [M] |
| Action catalog for the model (39 actions, id params → name slots) | `lacznik/ai/intents.py:119` | [H] |
| Generated tool documentation | `docs/AI_TOOLS.md` (`python -m lacznik tools-doc`) | [M] |
| MCP server (hand-written JSON-RPC over stdio) | `lacznik/mcp_server.py:135` | [M] |
| ACP agent for JetBrains Air (official SDK 1.1.0) | `lacznik/acp_agent.py:80` | [H] |
| ACP operator approval (`session/request_permission`) | `lacznik/acp_agent.py:223–234` | [H] |

**Counts (measured from the registry):** 58 tools = 22 read + 36 write. Write tool risk: 4 low, 31 medium,
1 high (`activate_shelter`). 20 tools are "on behalf" (only a human supervisor may ask, in their name).

**What a Tool record holds:** `name, description, kind (read/write), risk, min_role, params, guard, facts,
describe, on_behalf`. The guard is a plain Python function that returns a list of violations. Every write tool
becomes a **proposal**; nothing writes to the database without passing the guard.

**Jury line on "tool calling":** "The model does not call tools in a loop. It fills an action form; code turns
each action into a tool call, checks it with the guard and the verifier, and executes it. The same tools are open
to any MCP client and to JetBrains Air through ACP, with the same checks."

---

## 4. The pipeline (one message, end to end) [H]

`lacznik/ai/pipeline.py:112` `run()` — used by the web chat, the floating assistant, ACP and MCP.

```
message ─► 1 UNDERSTAND   understand.with_model (1 LLM call)  | no model → understand.with_parser
           ├─ chat → reply
           ├─ ask  → answer.answer: code collects facts, model phrases them
           └─ act  ▼
           2 RESOLVE      resolve.match: names → records (fold, Polish endings, Cyrillic, aliases)
           3 DECIDE       decide.*: empty slots → constraints → score → Hungarian
           4 PLAN         plan.Builder: steps with dependencies ({"$ref": step})
           5 CHECK        proposals.create (guard) → verify_all (verifier) → settle (decision table)
           6 ACT          proposals.execute → services → SQLite + hash-chained log
           7 EXPLAIN      outcome_lines + decision trace (trace.Trace)
```

| Stage | File:line | Priority |
|---|---|---|
| Orchestrator | `ai/pipeline.py:112` | [H] |
| Name resolver (`match`, thresholds `ACCEPT = 0.74`, `MARGIN = 0.08`) | `ai/resolve.py:204`, `:28–29` | [H] |
| Text folding (diacritics, Cyrillic → Latin, ł→l, w→v) | `ai/resolve.py:60` | [M] |
| Polish-ending similarity (`_tok_sim`: "Annę" ≈ "Anna") | `ai/resolve.py:70` | [M] |
| Plan builder (`Builder.build`, `decide_missing`, macros) | `ai/plan.py:98`, `:144`, `:257`, `:308` | [M] |
| Proposals: create / verify_all / settle / execute / approve | `ai/proposals.py:125`, `:170`, `:265`, `:235`, `:335` | [H] |
| Decision trace (sealed with SHA-256 in the log) | `ai/trace.py:44`, `:100` | [M] |

**Resolver rule worth remembering:** an id from the model is accepted only if the record with that id also
matches the words (`resolve.py:229`); otherwise the number is thrown away and the words are used. If two
records score within 0.08 of each other, the user gets a question ("Which Anna?") instead of a guess.

---

## 5. Decision-making structures [H]

### 5.1 Autonomy policy = a decision table `ai/proposals.py:37`
First matching row wins:

| # | Rule code | Condition | Outcome |
|---|---|---|---|
| 1 | `dr_guard` | the code guard found a violation | blocked |
| 2 | `dr_verifier_reject` | the verifier rejected | rejected |
| 3 | `dr_doubt` | the verifier is uncertain | pending (human) |
| 4 | `dr_parser_confirm` | read without a model (parser) | pending (human) |
| 5 | `dr_manual` | autonomy = manual | pending (human) |
| 6 | `dr_risk_needs_human` | risk above what the autonomy level allows | pending (human) |
| 7 | `dr_verified` | the verifier approved | execute |
| 8 | `dr_guard_only` | verifier unreachable, guard passed | execute |

`RISK_ALLOWED` (`proposals.py:33`): manual = nothing, assisted = low, auto = low + medium. High risk always
waits. **Know this:** 31 of 36 write tools are "medium", so in `auto` mode most verified steps run without a click.
Jury may ask: "Isn't that too much autonomy?" Answer: hard limits are in the guard, which runs again at execution;
the verifier must approve; manual mode is one click in the header.

### 5.2 Staffing decision tree `ai/rules.py:24` + `docs/DECISION_TREE.md`
Runs every autopilot cycle: who is over a limit → who can replace them → fill short shifts → call out more
volunteers if nobody is eligible. No language model.

### 5.3 Hard constraints (eligibility) `services/fatigue.py:260` `check_assignment`
Skill valid until the end of the shift · no overlap · ≤ 12 h in 24 h · ≤ 8 h continuous · rest after long block ·
fatigue below red at start · available · later shifts stay legal. Checked again when the action executes.

### 5.4 Ranking score `services/fatigue.py:305` `_score_candidate`
```
score = 40·skill/3 + 30·(1 − fatigue_at_start/100) + 15·(1 − hours_7d/40) + 10·language + 5·team     (0–100)
```
**Gotcha:** `decide.py:35` defines `WEIGHTS = {"skill": 40, "rest": 30, ...}` but nothing uses it; the real numbers
are hardcoded in `fatigue.py:307–313`. If the jury opens `decide.py`, the numbers match, but it is duplicated code
(TODO M4).

### 5.5 Hungarian algorithm `ai/decide.py:57` `hungarian()` and `:175` `fill_shifts()`
- Optimal one-to-one assignment of people to places, O(n³), pure Python, no SciPy.
- Why not greedy: greedy can give the only interpreter to shift 1 and leave shift 2 impossible.
  Test: `test_hungarian_beats_greedy`.
- Why not OR-Tools now: assignment is the classic problem the Hungarian algorithm solves exactly; CP-SAT is planned
  for multi-day rosters (FUTURE.md).

### 5.6 Fatigue score `services/fatigue.py:178` `_score`
```
fatigue = round(100 · min(1, max(h24/12, continuous/8, (self_report − 1)/4)))
green < 50 ≤ amber < 80 ≤ red
```
The worst of three ratios, so the reason is always one readable driver.

### 5.7 Task priority `services/projects.py:156`
```
priority = 4·severity(1–5) + 2·vulnerable(0/1) + min(5, waiting_min/15) + log2(1 + people_affected)
```

### 5.8 Supplies `ai/decide.py:234` `supply_need`, `:243` `best_warehouse`; `services/inventory.py`
- Quantity = what the site needs for the next 24 h; burn rate = max(modelled from occupancy, measured last 24 h).
- Source = warehouse with the most available stock. FEFO lots (first expired, first out, `inventory.py:144`).
- Scarce stock: `allocation_plan` (`inventory.py:293`) by priority, vulnerable share and deadline.

---

## 6. Report generation [M]

| Step | File:line |
|---|---|
| 1. Snapshot of computed facts written into the log first (so numbers can be cited) | `ai/reporter.py:40` |
| 2. Model writes sentences with `cites: [ids]` | `ai/reporter.py:99` |
| 3. Code drops citations to ids that were not given, flags sentences with no valid citation | `ai/reporter.py:73` |
| 4. Code flags numbers that do not appear in the cited entries | `ai/reporter.py:65` |
| 5. Verifier checks each sentence against its cited entries (`CHECK` prompt) | `ai/reporter.py:31` |
| 6. No model → deterministic summary from the same entries (method `rules`) | `ai/reporter.py:136` |
| PDF (fpdf2, DejaVu fonts) and CSV zip | `services/reports.py:180`, `:80` |
| Web routes | `web/app.py:923` (`/projects/{pid}/report.pdf`), `:931` (`.zip`) |

**Jury line:** "Every sentence in the AI summary cites a log entry; code checks that the ids exist and the numbers
appear in them, and a second model checks the meaning. Without a model you still get a cited summary."

---

## 7. Fallback systems [H]

| Ladder | Steps | Where |
|---|---|---|
| Understanding | cloud GLM → local Qwen3 8B → parser (plans wait for a human) | `llm.chain`, `pipeline.py:146–164`, `understand.py:195` |
| Verification | Qwen (other family) → local model ("fallback", self-check) → unreachable = guard only (`dr_guard_only`) | `verify.py:55`, `proposals.py:45` |
| Answers | model phrases facts → `rules.chat_answer` | `answer.py:67` |
| Report | model + checks → deterministic summary | `reporter.py:169` |
| Autopilot | never needs a model; verifier is a second opinion when reachable | `autopilot.py:74` |
| Speech to text | cloud Gemini 3.1 Flash Lite (OpenRouter) → local whisper (faster-whisper / openai-whisper / whisper.cpp) → voice note saved in the log | `services/speech.py:211`, `:258` |
| Map | offline voivodeship outlines when no tiles | `assets/poland_voivodeships.geojson`, `static/js/map.js` |
| Data | 87,806 PSP points offline snapshot; `shelters fetch` when online | `data/shelters/psp_snapshot.csv.gz` |

**Parser** (`understand.py:195`) understands: swap/replace a person, no-show / went home / arrived, "fix/fill the
shifts", "check/reserve supplies", and a new incident (fire, collapse, flood…) with a volunteer count. Everything it
reads waits for a human (`dr_parser_confirm`).

---

## 8. Trust and audit [H]

| Item | File:line | What |
|---|---|---|
| Hash-chained log ("black box") | `lacznik/logbook.py:20` `_digest` | `hash = sha256(prev_hash | canonical fields)`; editing any past entry breaks the chain |
| Chain check | `logbook.verify_chain`, CLI `python -m lacznik verify` | reports the first broken id |
| Demo of tampering | CLI `python -m lacznik tamper` | corrupts an entry so `verify` fails |
| Decision trace | `ai/trace.py:44`, digest `:100` | understand → resolve → decide → plan → verdicts → policy rule, sealed in the log |
| Automatic backups | `ai/autopilot.py:168` (every 30 min), `db.py:245` (keep newest 30) | versioned SQLite copies in `data/backups` |

---

## 9. Business logic without AI (services) [M]

`lacznik/services/` — plain Python, raises `ServiceError` with translated messages.

| File | Lines | What |
|---|---|---|
| `fatigue.py` | 647 | fatigue score, eligibility, candidates, swap, call-out, watch |
| `inventory.py` | 463 | lots (FEFO), reservations, transfers, consumption, forecast, expiry, allocation |
| `people.py` | 451 | people, skills, certificates, trainings, roles |
| `projects.py` | 439 | projects, tasks, priority, sites, occupancy |
| `reports.py` | 276 | PDF / CSV |
| `speech.py` | 293 | speech to text ladder |
| `shelters.py` | 188 | PSP refuge points (import, search) |
| `situation.py` | 117 | alerts for the dashboard and the autopilot |
| `incidents.py` | 73 | `open_incident`: project + supervisors + tasks + call-out |
| `notify.py` | 67 | notifications |

---

## 10. Data and seed [M]

- Schema: `lacznik/schema.sql` — 35 tables (people, skills, certificates, trainings, shifts, assignments,
  projects, tasks, sites, shelters, warehouses, items, stock_lots, reservations, assets, log, proposals, ai_runs,
  ai_steps, reports, chat_messages…).
- Seed (demo "winter blackout in Warsaw-Mokotów"): `lacznik/seed.py:88`. All times relative to the current hour.
  Seeded problems: Anna over the 24 h limit on tonight's medical shift (Ołeh = rested replacement); Michał over
  continuous hours; water at shelter A under 12 h; infant formula expiring in 4 days; an expired ration lot; generator
  under 6 h of fuel; urgent unassigned task; pending first-aid certificate.
- **Warning:** the autopilot fixes these problems within seconds of `serve`. See TODO H6 before the demo.

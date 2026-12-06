# Architecture map: Łącznik in one read

Łącznik is a crisis-coordination system for shelter managers. A language model reads messages; code makes every
decision; a human or the autonomy policy approves; everything is logged in a hash chain. It runs on one laptop,
with or without Internet, with or without a model.

Read this file top to bottom once (15 min). Then use section 4 ("I want to change X") as a lookup table.

---

## 1. Layers

```
┌──────────────────────────── INTERFACES (4 doors, one engine) ─────────────────────────────┐
│  Web app (FastAPI + Jinja)   Floating assistant ✦   JetBrains Air (ACP stdio)   MCP stdio │
│  web/app.py, templates/      static/js/quick_assistant.js   acp_agent.py      mcp_server.py│
└───────────────┬───────────────────────────┬───────────────────────────────┬───────────────┘
                │ chat / voice              │ every 5 min                    │ export
┌───────────────▼─────────────┐ ┌───────────▼─────────────┐ ┌────────────────▼──────────────┐
│ AI PIPELINE  ai/pipeline.py │ │ AUTOPILOT ai/autopilot.py│ │ REPORTER ai/reporter.py       │
│ understand → resolve →      │ │ alerts → rules.plan      │ │ snapshot → cited sentences →  │
│ decide → plan → check → act │ │ (no LLM) → check → act   │ │ code checks → verifier → PDF  │
└───────────────┬─────────────┘ └───────────┬─────────────┘ └────────────────┬──────────────┘
                │ proposals (never direct writes)                            │
┌───────────────▼────────────────────────────▼───────────────────────────────▼──────────────┐
│ CONTROL  ai/proposals.py: guard (code) → verifier (other model family) → DECISION_TABLE    │
│          ai/tools.py + tools_admin.py: 58 tools (22 read, 36 write), each with a guard      │
└───────────────┬───────────────────────────────────────────────────────────────────────────┘
                │ service calls
┌───────────────▼───────────────────────────────────────────────────────────────────────────┐
│ SERVICES (no AI)  services/: fatigue, inventory, people, projects, incidents, situation,   │
│                   shelters, reports, speech, notify                                        │
└───────────────┬───────────────────────────────────────────────────────────────────────────┘
                │ SQL in transactions (BEGIN IMMEDIATE)
┌───────────────▼───────────────────────────────────────────────────────────────────────────┐
│ STORAGE  SQLite (WAL) data/lacznik.db · schema.sql (35 tables) · logbook.py (SHA-256 chain)│
│          data/backups (every 30 min, newest 30) · data/shelters (87,806 PSP points)        │
└───────────────────────────────────────────────────────────────────────────────────────────┘
        side: ai/llm.py = one OpenAI-compatible client, failover chains cloud → local → none
```

**Rule of the codebase:** the arrows go down. Models never write. Services never call a model. Every business
write goes through a service (and, for AI-made changes, through a proposal). Exception to know: `web/app.py` reads
SQL directly for some pages (21 places) and writes only login sessions and the UI language itself.

---

## 2. The six flows you must be able to draw

### 2.1 Chat message (web, floating assistant, ACP, MCP) — `ai/pipeline.py:112`
```
"Znajdź zastępstwo za Annę"
 1 understand.with_model  → {"kind":"act","actions":[{"action":"swap_shift","args":{"from_person":"Anna Kowalska"}}]}
   (no model? understand.with_parser does the same for common commands; its plan waits for a human)
 2 resolve.match          → Anna Kowalska = person 7; her next shift = "Punkt medyczny — noc"
 3 decide.best_for_shift  → hard rules filter → score → Ołeh Kowalenko 79.4/100
 4 plan.Builder           → step: swap_shift(shift, from=7, to=Ołeh) + reason written by code
 5 proposals.create       → guard ok → verify_all (Qwen: approve) → settle (DECISION_TABLE: dr_verified)
 6 proposals.execute      → services.fatigue.swap → SQLite + log entry #N (hash chained)
 7 answer                 → "✔ #1 Zamiana…" + "↳ why"; trace /ai/runs/<id>
```
Number of model calls: **1** (understand) + **1** (verifier). A question adds 1 (phrase the facts).

### 2.2 Question — `ai/answer.py:67`
```
"Kto jest najbardziej zmęczony?" → understand: kind "ask", topics ["fatigue"]
 → facts_for: code runs read tools (fatigue_board…) → model phrases FACTS only (max 8 lines)
 → no model: rules.chat_answer (generic situation summary — TODO M1)
```

### 2.3 Autopilot — `ai/autopilot.py:74` (every 300 s, also "Sprawdź teraz")
```
situation.alerts → notify staff about new critical alerts (once per alert per 2 h)
 → if alerts or shifts changed: rules.plan (staffing tree, Hungarian fill, supply forecast, urgent tasks)
 → each proposal: guard → verifier if reachable → policy → execute
 → identical proposals are not repeated within 6 h; backup at most every 30 min
```

### 2.4 Report — `ai/reporter.py:169` + `services/reports.py:180`
```
snapshot of facts → log entry → model writes sentences with cites → code drops bad ids, flags numbers not in the
cited entries → verifier checks meaning → PDF (fpdf2, DejaVu) + CSV zip. No model: deterministic cited summary.
```

### 2.5 Voice — `services/speech.py:258`, `static/js/voice.js`
```
browser records → converts to 16 kHz mono WAV → POST /api/assistant/voice
 → STT_CLOUD (OpenRouter Gemini 3.1 Flash Lite) → STT_LOCAL (whisper.cpp / faster-whisper / openai-whisper)
 → transcript goes into the text box; the person reads it and presses Send (never auto-sent)
 → all failed: the recording is saved as a voice note in the log
```

### 2.6 IDE (JetBrains Air) — `acp_agent.py`
```
Air starts: python -m lacznik acp (from ~/.jetbrains/acp.json, written by `python -m lacznik install-acp`)
 → initialize → session/new → session/prompt
 → the same pipeline.run; plan streamed as ACP plan entries; tool calls shown
 → waiting proposals → session/request_permission (Approve / Reject in the IDE)
 → slash commands without a model: /status /approvals /autopilot /report /verify /offline on|off /lang /help
```
Verified in the cloud copy on 6 Dec: `initialize`, `session/new`, `session/prompt` answer correctly in rule mode.
Not yet verified inside Air on the Mac (TODO H8).

---

## 3. Directory map (with size and what to read)

```
lacznik/
  __main__.py      196  CLI: setup reset serve acp mcp install-acp doctor shelters backup verify tamper tools-doc
  config.py        105  .env loader + every limit (read fully: 5 min)                         [H]
  db.py            250  SQLite helpers, tx(), frozen_time for the seed, backups                [L]
  schema.sql       ---  35 tables                                                               [M]
  logbook.py        80  hash-chained log (read fully: 3 min)                                    [H]
  seed.py          430  demo scenario, times relative to now                                    [M]
  i18n.py          351  log/outcome texts (pl, en, uk, ru tuples)                               [L]
  i18n_ui.py       985  UI texts, 107 KB                                                        [L]
  i18n_ai.py       136  AI texts                                                                [L]
  acp_agent.py     311  JetBrains Air agent                                                     [H]
  mcp_server.py    152  MCP server                                                              [M]
  ai/
    pipeline.py    229  THE orchestrator (read fully: 10 min)                                   [H]
    understand.py  241  prompt #1 + validate + parser (read fully: 15 min)                      [H]
    intents.py     186  action catalog + KNOWN RECORDS                                          [M]
    resolve.py     270  names → records                                                         [M]
    decide.py      257  Hungarian + choices with "why" (read the docstring + hungarian)         [H]
    plan.py        341  plan builder                                                            [M]
    proposals.py   407  guard, DECISION_TABLE, settle, execute, approve (read lines 1–50)       [H]
    verify.py      105  prompt #2, verifier                                                     [H]
    answer.py       83  prompt #3, questions                                                    [M]
    reporter.py    188  prompt #4, cited report                                                 [M]
    rules.py       141  deterministic planner for the autopilot                                 [M]
    autopilot.py   175  the loop                                                                [M]
    llm.py         432  model client, failover, doctor                                          [M]
    trace.py       165  decision trace                                                          [L]
    tools.py       971  read tools + write tools + guards                                       [M]
    tools_admin.py 772  more write tools                                                        [L]
    tools_doc.py    80  writes docs/AI_TOOLS.md                                                 [L]
    agents.py        8  old import path shim (dead weight)                                      [L]
  services/        ~2,500 lines of business rules (fatigue.py is the one to know)               [M]
  web/
    app.py        1071  99 routes in one file                                                   [M]
    templates/      24  Jinja pages; base.html = header + nav + floating assistant              [H for UI work]
    static/css/app.css 263  one stylesheet                                                      [H for UI work]
    static/js/       5  app.js, assistant.js, quick_assistant.js, voice.js, map.js              [M]
tests/  82 tests: test_ai.py 50, test_outputs.py 17, test_core.py 15; FakeLLM in conftest.py
docs/   ARCHITECTURE, AI_MODES, AI_TOOLS (generated), DECISION_TREE, DATASETS, DEMO, PITCH, HANDOFF_PROMPT
```
Total Python + templates + JS + CSS: about 15,800 lines.

---

## 4. "I want to change X" lookup

| I want to… | Go to |
|---|---|
| change what the model is told | `ai/understand.py:28` (reading), `ai/verify.py:24` (checking), `ai/answer.py:29`, `ai/reporter.py:24` |
| switch to a local model | `.env`: `LLM_PLANNER=ollama:qwen3:8b`, `LLM_VERIFIER_1=ollama:qwen3:8b` (or `LLM_OFFLINE_MODEL`) |
| change limits (hours, fatigue, stock) | `config.py:80–101` or `.env` `LACZNIK_*` |
| change who gets picked | `services/fatigue.py:305` (score), `:260` (hard rules) |
| change what runs automatically | `ai/proposals.py:33` (`RISK_ALLOWED`), `:37` (`DECISION_TABLE`), a tool's `risk=` |
| add an action the model can use | add a `@tool(kind="write", …)` with a guard in `ai/tools.py`; the catalog updates itself; run `python -m lacznik tools-doc` |
| teach the offline parser a phrase | `ai/understand.py:195` `with_parser` |
| change the navigation / look | `web/templates/base.html:17–36`, `web/static/css/app.css` |
| change a UI text | `lacznik/i18n_ui.py` (4-tuple: pl, en, uk, ru); a test fails on untranslated template text |
| change the demo scenario | `lacznik/seed.py:88`, then `python -m lacznik reset` |
| change the PDF | `services/reports.py:180` |
| see why the AI did something | web: Ustawienia → Dziennik decyzji AI (`/ai/runs/<id>`) |

---

## 5. Why it is built this way (short decision records)

| Decision | Why | Trade-off you accept |
|---|---|---|
| Model reads, code decides | old agents invented ids, picked the wrong agent, could not chain steps (seen in 31 logged runs) | the model cannot do something the catalog does not offer |
| Names, not ids, in the prompt | an invented id becomes impossible by construction (`test_action_catalog_has_no_id_slots`) | a resolver with fuzzy matching is needed |
| Hungarian, pure Python | exact optimum for one-to-one assignment, O(n³), offline, no dependency | not for multi-day rosters (CP-SAT later) |
| Verifier of another family | self-preference bias; shared blind spots | 1 extra call; offline it is a self-check |
| Decision table for autonomy | readable, testable, shown in the trace | 8 fixed rows; no learning |
| Server-rendered Jinja + vanilla JS | no build step, works on a phone over LAN, fast to change at a hackathon | less interactive UI |
| SQLite + hash chain | one file, offline, tamper-evident | one server; not multi-site |
| One OpenAI-compatible client | cloud → local is a `.env` line | provider-specific features unused |
| Parser as the last step | the system keeps working with no model at all | understands a few patterns; always asks a human |

---

## 6. Complexity hotspots (where bugs and confusion live)

Measured with `radon cc` (grade F = cyclomatic complexity over 40, E = 31–40):

| Function | File:line | Grade |
|---|---|---|
| `run` | `ai/pipeline.py:112` | F (53) |
| `match` | `ai/resolve.py:204` | F (46) |
| `plan` | `ai/rules.py:24` | F (44) |
| `validate`, `with_parser` | `ai/understand.py:93`, `:195` | E (35) |
| `open_incident` | `services/incidents.py:31` | E (33) |
| `Builder.decide_missing` | `ai/plan.py:257` | E (31) |

Do not refactor these before the pitch. Know that they exist, and say "next step: split into smaller functions".

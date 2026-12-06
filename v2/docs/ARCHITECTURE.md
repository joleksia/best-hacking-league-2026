# Architecture — Łącznik v2

Where it goes: `v2/docs/ARCHITECTURE.md`. The rules themselves are in [TREE.md](TREE.md); this page explains how the
code is put together around them.

## The principle: the model reads, code decides

A language model is good at understanding messy human language and bad at being consistent about ids, numbers and
limits. Łącznik splits the work along that line:

| The model does | Code does |
|---|---|
| translates the request and picks the goal (`ai/router.py`) | finds people, tasks and items **by name** |
| drafts a plan for a big goal (`ai/planner.py`) | runs the plan as a **dry run on a copy** of the database |
| checks a plan as a second, different model (verifier) | decides whether it runs, waits in Approvals or comes back with a warning |
| phrases answers and report summaries | builds the facts snapshot; keeps only report sentences that cite real log entries |
| — | every write: fixed recipe steps, preconditions, fatigue limits, one transaction, hash-chained log |

The model never writes to the database directly, never chooses an id, and is never needed for the autopilot.

## Layers

```
Ways in      web portal + ✦ floating assistant (web/) · JetBrains Air over ACP stdio (acp_agent.py)
             · MCP stdio (mcp_server.py) · CLI (python -m v2)
                 │  every channel uses the same router, recipes, tools and database
AI           ai/router.py (goal) · ai/planner.py (big goals) · verifier · ai/speech.py · ai/llm.py
                 │
Decisions    recipes.py (fixed order of tools, big-change checks, replacement search)
             rules.py (fatigue %) · approvals.py (autopilot / assisted / manual) · settings_tree.py
                 │
Tools        tools/{people,tasks,supplies,incidents,info}.py — atomic, each checks its own preconditions
                 │  tx() = one transaction
Storage      SQLite (schema.sql, db.py) · hash-chained log · PSP shelters dataset
Background   autopilot.py, every 5 minutes, no model
```

## One request, end to end

1. **Input.** Typed, or spoken: cloud speech → whisper.cpp → if both fail, a voice note is saved in the log.
2. **Router.** One prompt (`ai/prompts/router.{pl,en}.md`) translates the message and picks one route:
   - **goal** → code resolves names → a recipe runs its mandatory steps, as the person, in one transaction;
   - **big goal** → planner → dry run on a copy → verifier → revise (up to 2 rounds) → run, or wait in Approvals;
   - **question** → answer from a fresh snapshot of the database;
   - **volunteer report** → summary + importance → note, approval or alert.
3. **Tools.** Each atomic tool checks its preconditions and writes a log entry linked to the previous one by hash.
4. **Big changes** (releasing >70 % of a project, assigning someone with ≥12 h in 24 h or without the skill,
   closing or deleting a project) come back as a warning with a safer option and a Force button.

## Resilience: three steps down, never stuck

| Step | Main model | Verifier | Speech |
|---|---|---|---|
| 1. Cloud | `zai:glm-5.2` | `openrouter:qwen/qwen3.8-27b` (another family) | Gemini Flash Lite via OpenRouter |
| 2. Local | `ollama:qwen3:8b` | `ollama:qwen3:8b` (self-check) | whisper.cpp |
| 3. No model | plain forms in the portal | — | voice note in the log |

All models go through one OpenAI-compatible client (`ai/llm.py`), so moving cloud → local is a `.env` change.
Settings → "Simulate cloud outage" shows the offline path live. The autopilot runs the same at every step.

## Autopilot (no model)

Every 5 minutes: fatigue warnings at 80 % and replacement or release at 100 %, crisis rotation, hand-overs on
continuous tasks, task check cards at the estimated end, the "staff exhausted" alert, and a grouped list of missing
information. The autonomy mode decides what runs alone: **autopilot** (everything), **assisted** (high-risk waits),
**manual** (everything waits).

## Trust and audit

- **Hash-chained log:** every change is sealed; `make verify` checks the chain.
- **Cited reports** (`reports.py`): PDF + CSV zip; the model's summary keeps only sentences citing real log entries;
  without a model, code writes the summary.
- **Editable rules:** every threshold and fatigue preset is on Settings → Decision tree.
- **Secrets:** API keys only in `.env` (git-ignored).

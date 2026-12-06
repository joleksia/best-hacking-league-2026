# Łącznik v2

Łącznik coordinates volunteers in a crisis: projects (incidents), tasks, people and their fatigue, stock and
equipment, and victims. v2 is a rebuild of v1 with one idea: **code decides, the language model only translates
and picks the goal.** Every rule lives in one place, [docs/TREE.md](docs/TREE.md) (the decision tree). It is the
source of truth, and the code and tests follow it.

## Run it

From the repository root (Python 3.11 or newer):

```bash
make install                 # fresh .venv + dependencies
cp .env.example .env         # then add ZAI_API_KEY / OPENROUTER_API_KEY
make doctor                  # which models and speech engines answer
make                         # portal + autopilot → http://localhost:8090
```

The first start loads demo data (a flood in Nysa, 15 people). Every demo PIN is `1234`. `make reset` reloads the
demo relative to now; `LACZNIK_V2_SEED=0` starts with an empty database. With `LACZNIK_HOST=0.0.0.0` (the default
in `.env.example`) phones on the same Wi-Fi open the LAN address that `make` prints.

Every entry point reads the repository's `.env` itself (`v2/config.py`); a variable already set in the shell wins.
Without make: `python -m v2 serve | seed | reset | doctor | verify | mcp | acp | install-acp`.

Local speech recognition: run a whisper.cpp server (multilingual "small" model) and point `STT_WHISPERCPP_URL` at
it, e.g. `http://127.0.0.1:2022`.

## Test it

```bash
make test
```

The tests need no network and no model: a stand-in model, a stand-in whisper.cpp server and a stand-in ACP client
are used. They cover every branch of the tree, the autopilot, the portal pages in all three languages, the model
layer, speech, MCP and the ACP agent over stdio.

## How it works

```
message (typed or spoken) ─► speech: cloud ► whisper.cpp ► voice note in the log
        │
        ▼
router prompt: translate + pick the goal       (ai/router.py, ai/prompts/router.{pl,en}.md)
        │  goal ──► code finds the people/tasks/items by name ──► recipe runs as the person
        │  big goal ──► planner ► dry run on a copy ► verifier ► revise (2 rounds) ► run or Approvals
        │  question ──► answer from a snapshot of the state
        │  volunteer report ──► summary + importance ► note / approval / alert
        ▼
recipes (recipes.py): the mandatory steps in order, inside one transaction
        e.g. release = unassign from every task ► rest ► find the least-tired qualified replacement
        │
        ▼
atomic tools (tools/*.py): each checks its own preconditions ► hash-chained log
```

The **autopilot** (autopilot.py) runs every 5 minutes without any model:

- fatigue warnings at 80 %, and replacement or release at 100 %;
- crisis rotation when nobody is left;
- hand-over on continuous tasks;
- task check cards at the estimated end time;
- the "staff exhausted" alert;
- the grouped list of missing information.

The **autonomy mode** decides whether its actions run or wait in Approvals:

- **autopilot:** everything runs;
- **assisted:** high-risk actions wait;
- **manual:** everything waits.

**Big changes** come back as a warning with a safer option and a Force button. These are:

- releasing more than 70 % of a project's people;
- assigning someone with 12 h or more worked in the last 24 h;
- assigning someone without the skill;
- closing or deleting a project.

Every threshold is editable on **Settings → Decision tree**, and so are the fatigue presets:

| Preset | Max h / 24 h | Max h non-stop | Warn / no new assignment / release |
|---|---|---|---|
| default | 12 | 8 | 80 / 90 / 100 % |
| flood | 12 | 6 | 80 / 90 / 100 % |
| fire | 10 | 4 | 75 / 85 / 100 % |
| earthquake | 12 | 6 | 80 / 90 / 100 % |
| accident | 12 | 8 | 80 / 90 / 100 % |
| derailment | 12 | 6 | 80 / 90 / 100 % |
| refugees | 12 | 8 | 80 / 90 / 100 % |

## Files

| Path | What it is |
|---|---|
| `docs/TREE.md` | the decision tree: rules, recipes, task types, fatigue, presets, verifier, settings |
| `schema.sql`, `db.py` | one SQLite file; settings with defaults; `tx()` = one transaction |
| `tools/` | atomic tools, each with the same docstring: Recipe / Needs / Does / Logs |
| `recipes.py` | recipes: fixed order of tools, big-change checks, replacement search |
| `rules.py` | fatigue %: max of hours in 24 h, hours non-stop, self-reported tiredness |
| `autopilot.py`, `approvals.py` | the model-free cycle and the approval queue with the three modes |
| `settings_tree.py` | the editable variables of the tree, their ranges, the presets |
| `ai/llm.py` | one OpenAI-compatible client, with a failover chain per role: cloud, then local (Ollama), then forms |
| `ai/router.py`, `ai/planner.py` | the model's whole job; the prompts are in `ai/prompts/` (Polish and English) |
| `ai/speech.py` | speech to text: cloud, then whisper.cpp, then a voice note |
| `web/` | FastAPI + Jinja2 portal in Polish, English and Ukrainian; one write handler, `POST /do/<tool>`; the ✦ floating assistant on every page |
| `reports.py` | project report: PDF + CSV zip; the model writes the summary, code keeps only sentences that cite real log entries (no model: code writes it) |
| `mcp_server.py` | the same tools for MCP clients |
| `acp_agent.py` | the ACP agent for JetBrains Air (stdio); setup in [docs/IDE.md](docs/IDE.md) |
| `config.py`, `__main__.py` | `.env` loading for every entry point; the `python -m v2` command line |
| `seed.py` | demo data |
| `shelters_poland.csv.gz` | 87,806 PSP refuge points, all of Poland (CC BY 4.0), loaded once; a clustered layer on the dashboard map and the nearest 24 h points per project in the assistant's facts ([docs/DATASETS.md](docs/DATASETS.md)) |
| `shelters_warsaw.csv`, `assets/` | the 302-point Warsaw subset (fallback, tests); voivodeship outlines (offline map background); DejaVu fonts |

## Models and keys (`.env`; see `.env.example`)

| Variable | Role |
|---|---|
| `LLM_PLANNER` | main model chain, e.g. `zai:glm-5.2` (needs `ZAI_API_KEY`) |
| `LLM_VERIFIER_1` | verifier, e.g. `openrouter:qwen/qwen3.8-27b` (needs `OPENROUTER_API_KEY`); without it the main model checks itself |
| `LLM_OFFLINE_MODEL`, `LLM_OFFLINE_VERIFIER` | local model tried last, e.g. `ollama:qwen3:8b`; `off` to skip |
| `STT_CLOUD`, `STT_WHISPERCPP_URL` | speech: cloud model (needs `OPENROUTER_API_KEY`), then whisper.cpp servers |
| `LACZNIK_PROMPT_LANG` | `en` (default) or `pl`: which prompt set is used |
| `LACZNIK_V2_AUTOPILOT` | `1` (default) runs the autopilot inside the web process; `0` turns it off |
| `LACZNIK_TZ` | time zone for display, default `Europe/Warsaw` (times are stored in UTC) |

Settings → "Simulate cloud outage" skips every cloud model and cloud speech, to show the offline path.

## MCP

Add this to an MCP client's configuration, for example Claude Desktop:

```json
{"mcpServers": {"lacznik": {"command": "/path/to/best-hacking-league-2026/.venv/bin/python",
  "args": ["-m", "v2", "mcp"], "cwd": "/path/to/best-hacking-league-2026",
  "env": {"LACZNIK_MCP_USER": "Ewa Zielińska"}}}}
```

The server offers `ask` (plain language), `state`, and every recipe and tool, with names instead of ids. A big
change answers with a warning until the call is repeated with `"force": true`.

## Changed from v1

- **Kept:** the hash-chained log, the Polish/English/Ukrainian UI, people and organization, MCP, the cloud → local
  model failover, speech with a voice-note fallback.
- **Kept:** the ACP agent for JetBrains Air (rewritten over the v2 router) and the floating assistant.
- **Dropped:** certificates, Russian, and the in-process Python whisper engines (whisper.cpp is
  enough).
- **Added:** the PSP shelters map layer for all of Poland (87,806 points), clustered by viewport.
- **Kept:** the project report: PDF + CSV with an AI summary in which every sentence cites log entries (`reports.py`).
- **Postponed:** trainings.

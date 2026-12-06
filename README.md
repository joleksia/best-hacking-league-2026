# Łącznik — local AI agent for crisis coordination

**Best Hacking League 2026 · AI challenge "Lokalni agenci: Modele Odporne na Kryzys" · team The Beatles**

Łącznik coordinates volunteers, tasks, supplies and shelters during a crisis (flood, fire, blackout, refugees). A
supervisor types or speaks a request in Polish, English or Ukrainian; a language model only **translates it and picks
the goal**, and **code decides**: it finds the people and places by name, runs the mandatory steps of a recipe in one
transaction, checks fatigue limits, and seals every change in a hash-chained log. It keeps working when the Internet
goes down: cloud model → local model (Ollama) → plain forms, and the autopilot never needs a model.

The code lives in [`v2/`](v2/). The rules are written down once, in the decision tree
[`v2/docs/TREE.md`](v2/docs/TREE.md); code and tests follow it.

## Quick start (Python 3.11+)

```bash
make install                 # fresh .venv + dependencies
cp .env.example .env         # add ZAI_API_KEY and OPENROUTER_API_KEY (or point LLM_PLANNER at Ollama)
make doctor                  # shows which models and speech engines answer
make                         # http://localhost:8090 — demo PIN 1234 for everyone
```

Phones on the same Wi-Fi open the LAN address that `make` prints. `make reset` reloads the demo (a flood in Nysa,
15 people) relative to now. `make test` runs the test suite without network or model.

## Ways in

| Channel | How |
|---|---|
| Web portal | `make` → dashboard, projects, people, supplies, approvals, settings, decision tree, log; ✦ assistant on every page (Ctrl+K), 🎤 speech input |
| JetBrains Air (ACP over stdio) | `make acp-install`, restart the IDE, pick "Lacznik" — [v2/docs/IDE.md](v2/docs/IDE.md) |
| MCP clients | `python -m v2 mcp` — [v2/README.md#mcp](v2/README.md#mcp) |
| Command line | `python -m v2 serve | seed | reset | doctor | verify | mcp | acp | install-acp` |

## How it works

```
request (typed or spoken) ─► speech: cloud ► whisper.cpp ► voice note in the log
        ▼
router prompt: translate + pick the goal      (the model's whole job)
        ├─ goal      ─► code resolves names ─► recipe (fixed steps, one transaction) ─► atomic tools ─► hash-chained log
        ├─ big goal  ─► planner ► dry run on a copy ► verifier (another model) ► revise ► run or Approvals
        ├─ question  ─► answer from a fresh snapshot of the database
        └─ report    ─► summary + importance ► note / approval / alert
autopilot (every 5 min, no model): fatigue warnings and replacements, rotation, hand-overs, task checks, missing data
```

Autonomy modes (autopilot / assisted / manual) decide what runs alone and what waits in Approvals. Big changes
(releasing most of a team, overworked or unqualified assignments, closing a project) come back as a warning with a
safer option and a Force button. Details: [v2/README.md](v2/README.md).

## Models

| Role | Default | Offline |
|---|---|---|
| main (router, answers) | `zai:glm-5.2` (Z.ai) | `ollama:qwen3:8b` |
| verifier (big plans) | `openrouter:qwen/qwen3.8-27b` (another family) | `ollama:qwen3:8b` |
| speech | `openrouter:google/gemini-3.1-flash-lite` | whisper.cpp (multilingual small) |

The cloud models are used for hardware reasons during the hackathon; every role falls back to a local model and
then to rule mode/forms. Settings → "Simulate cloud outage" shows the offline path live.

## Datasets

PSP refuge points ("Punkty schronienia w Polsce", KG PSP, CC BY 4.0), Natural Earth voivodeship outlines (public
domain), a synthetic demo scenario. Sources, licences and processing: [v2/docs/DATASETS.md](v2/docs/DATASETS.md).

## History

The first version (v1, package `lacznik/`) is preserved in the git tag [`v1-final`](../../tree/v1-final).
v2 is a smaller rebuild around the decision tree; the differences are listed in [v2/README.md](v2/README.md).

Licence: see [LICENCE](LICENCE).

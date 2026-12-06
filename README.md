# Łącznik — AI crisis coordination that keeps working offline

**Best Hacking League 2026 · AI challenge "Lokalni agenci: Modele Odporne na Kryzys"**
Submission by **42warsaw** team **The Beatles**:
- @joleksia: Jakub Oleksiak (leader)
- @zogorzeb: Zofia Gorzęba (thinking)
- @esyaman: Esat Yaman (muscles)

> **Po polsku w skrócie.** Łącznik to system koordynacji schronień, personelu, wolontariuszy i zapasów
> inspirowany Sahana Eden, zbudowany od zera wokół zasady **„model czyta, kod decyduje”**. Model językowy
> zamienia wiadomość (pisaną albo mówioną 🎤) na strukturę z nazwami — bez identyfikatorów i bez wyborów.
> Kto, ile i skąd wybierają modele decyzyjne w kodzie (twarde limity czasu pracy → ocena wielokryterialna →
> algorytm węgierski), a reguły, niezależny weryfikator z innej rodziny modeli i tabela autonomii sprawdzają
> każdy krok. Działa na jednym laptopie, telefony łączą się przez lokalną sieć Wi-Fi; bez chmury przechodzi na
> model lokalny, a bez żadnego modelu — na parser poleceń, przy czym autopilot w ogóle nie potrzebuje modelu.
> Dostępny w przeglądarce, w JetBrains IDE (ACP) i dla dowolnego klienta MCP. Mapa: 87 806 punktów PSP.
> Pitch i obrona architektury: [docs/PITCH.md](docs/PITCH.md).

![Dashboard](docs/screenshots/dashboard.png)

## What it does

| Area | Features |
|---|---|
| **Organization** | Organization tree → clusters (functional sectors, as in the UN cluster approach) → teams with leaders |
| **People** | Two roles only: **Supervisor** (full access) and **Volunteer**; personal data incl. emergency contact, address, phone, driving licence, blood type, allergies, languages |
| **Skills & trust** | Skills with levels and expiry; certificates verified **only by a human supervisor**; trainings created by supervisors — marking a participant *passed* grants the skill automatically |
| **Volunteers & fatigue** | Works without volunteers using the portal: **the schedule counts as hours worked** (check-in/out optional); fatigue score (0–100) with the reason; rest rule after long duty; **automatic decision tree** ([docs/DECISION_TREE.md](docs/DECISION_TREE.md)): relieve, swap, fill short shifts, ask supervisors for more volunteers |
| **Incidents = projects** | Every incident is its own project, with **several supervisors** (and a supervisor can lead several incidents); the AI opens a new incident in one step: project, incident task, supply task, volunteer call-out |
| **Logistics** | Warehouses, stock lots with expiry (FEFO), transfers, reservations, priority allocation when stock is short, consumption forecasts (hours of supply left), assets incl. generators with live fuel runtime |
| **Map** | All 87,806 PSP refuge points from gdziesieukryc.pl data, filters, offline outline map; attach a point to a project, assign a team and stock, record occupancy |
| **Reports** | PDF and CSV (ZIP) per project: AI summary where every sentence cites log entries, communication log, task log, status updates, resource status, log-chain check |
| **AI** | **The model reads, code decides**: one structured-output call turns a message into actions with names; code resolves names, **decision models** choose people/shifts/quantities (constraints → score → Hungarian assignment), plans have dependencies, guard + independent verifier + policy table check each step; **autopilot on by default** and model-free; signed decision log; 🎤 speech to text; MCP server |
| **Resilience** | Hash-chained log ("black box"), automatic versioned backups, failover cloud → local model → parser (the decisions never depend on a model), speech: cloud → local whisper → voice note, phones on a local network without Internet |
| **Languages** | Polish, English, Ukrainian, Russian (UI, notifications, assistant answers) |

## Quick start

Requirements: **Python 3.11+** (tested on 3.11, 3.12 and 3.13). No GPU, no Docker.

```bash
git clone https://github.com/joleksia/best-hacking-league-2026.git
cd best-hacking-league-2026
python -m venv .venv
# Windows: .venv\Scripts\activate     macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # Windows: copy .env.example .env  — then put your API keys in .env
python -m lacznik setup     # database + 87,806 PSP refuge points (offline copy) + demo scenario
python -m lacznik serve     # prints the addresses for this laptop and for phones
```

Open `http://127.0.0.1:8000`, log in with any demo account (**PIN 1234**), e.g. *Ewa Zielińska* (supervisor),
*Tomasz Wójcik* (supervisor, shelter manager) or *Ołeh Kowalenko* (volunteer). Phones on the same Wi-Fi open the
LAN address printed by `serve` (also shown as a QR code on the dashboard).

Without any API key everything works in **rule mode**. Add keys to `.env` to enable the language models, then check
them with `python -m lacznik doctor` (one tiny tool-calling request per model).

Useful commands: `python -m lacznik reset` (fresh demo, times relative to now) · `shelters fetch` (download
the current official PSP file while online) · `backup` · `verify` (log hash chain) · `install-acp`.

## JetBrains IDE (Air) via ACP

```bash
python -m lacznik install-acp      # adds "Lacznik" to ~/.jetbrains/acp.json with absolute paths
```

Restart the IDE, open the Air tool window and choose **Lacznik**. The agent speaks ACP over stdio
(official `agent-client-protocol` SDK) and shares the database with the web app. It streams the pipeline as
an ACP plan, shows every tool call and asks the operator with `session/request_permission` for every action
that waits for a human. Slash commands work without any model: `/status`, `/approvals`, `/autopilot`,
`/report` (writes PDF + CSV), `/verify`, `/offline on|off`, `/lang pl|en|uk|ru`.
A manual configuration example is in [`acp.json.example`](acp.json.example).

## MCP server (any MCP client)

```bash
python -m lacznik mcp      # stdio; example client config: mcp.json.example
```

Tools: `ask` (plain language → the whole pipeline), every read tool, and every action as `act_<name>` with **name**
slots (no ids). The client's model gets no shortcut: the same name resolution, decision models, guard, verifier,
policy, log and decision trace as the web chat. It acts as `LACZNIK_MCP_USER` (default: the first supervisor).

## Cloud, local (offline) and no-model mode: same code

All providers speak the OpenAI-compatible `/chat/completions` API, so switching is a change in `.env`. Each role is
a failover chain; the defaults:

```ini
LLM_PLANNER=zai:glm-5.2                      # reads messages (GLM directly from Z.ai)
LLM_REPORTER=zai:glm-5.2                     # report summaries
LLM_VERIFIER_1=openrouter:qwen/qwen3.8-27b   # the verifier: another model family, the only OpenRouter model
```

An `LLM_VERIFIER_2` line in an old `.env` is ignored.

**Offline mode:** after the cloud models, every chain automatically tries a **local model on Ollama**
(`LLM_OFFLINE_MODEL=ollama:qwen3:8b`, and the same model as verifier `LLM_OFFLINE_VERIFIER=ollama:qwen3:8b`;
`OLLAMA_API_KEY` optional) and only then falls back to the **parser** (its plans wait for a human). An 8B model is
enough because it only fills a JSON intent with names it can copy; it never runs a tool loop. Run `ollama pull qwen3:8b` once while online. The
*no cloud* switch on the dashboard cuts only the cloud, so the pill goes *Cloud → Local*, and to *Rules* if Ollama is
not running. Diagrams of every mode and of the rule-based fallback: [docs/AI_MODES.md](docs/AI_MODES.md).

| Provider | Base URL | Key |
|---|---|---|
| `zai` (GLM) | `https://api.z.ai/api/paas/v4` (Coding Plan: `…/api/coding/paas/v4`) | `ZAI_API_KEY` |
| `openrouter` | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` |
| `ollama` | `http://localhost:11434/v1` (`OLLAMA_BASE_URL`) | `OLLAMA_API_KEY` (optional) |
| `lmstudio` / `llamacpp` | localhost | none |
| `custom` | `CUSTOM_BASE_URL` (vLLM, LiteLLM …) | `CUSTOM_API_KEY` |

Reasoning models (GLM 5.x thinks by default) spend hidden tokens before the visible answer, and those tokens
count against the output limit. `LLM_THINKING=off` (default) switches thinking off where the provider allows it
(Z.ai: `thinking.type=disabled`, falling back to `reasoning_effort=low` for models that refuse; OpenRouter:
`reasoning.effort=low`; Ollama and other local servers: `reasoning_effort=none`, so Qwen3 does not think). Cut-off answers are retried automatically with a larger budget.

The challenge allows cloud models for hardware reasons when the solution could run as required with enough
budget: here the local path is the same code with a different `.env`, and rule mode keeps the core working even
with no model at all.

## The model reads, code decides

```
message (typed, 🎤 spoken, IDE, MCP)
  1 UNDERSTAND  language model → {kind, actions with NAMES, question topics}   (no model: parser)
  2 RESOLVE     names → records: Polish inflection, Cyrillic, aliases; ambiguous → a question, never a guess
  3 DECIDE      decision models fill what the message left open: who (hard limits → score → Hungarian),
                which shift, how much (24 h forecast), from where (warehouse with stock)
  4 PLAN        steps with dependencies ("grant the skill to the person created in step 1")
  5 CHECK       code guard → verifier of another model family ("does this match the request?") → policy table
  6 ACT         services → SQLite + hash-chained log
  7 EXPLAIN     every step says why; the decision trace is signed into the log
questions: code collects the facts for the topics, the model only phrases them
```

- **Why.** In our own logs the old tool-calling agents invented ids (person 25, shift 192), were routed to an agent
  without the needed tool, and could not chain "create a person, then grant a skill". A language model is good at
  reading people and bad at choosing among 40 volunteers under fatigue law; so it no longer chooses. One call per
  message instead of up to ~15.
- The verifier comes from **a different model family** because a model judging its own output tends to favour it
  ([Panickssery et al., NeurIPS 2024](https://arxiv.org/abs/2404.13076)); it receives facts pulled from the
  database by code. The remaining risk is a misread message, which is exactly what it checks.
- Multi-agent systems fail in recognisable ways (specification, inter-agent misalignment, missing verification;
  [Cemri et al., 2025](https://arxiv.org/abs/2503.13657)); here there is one reader, decisions are code, and
  verification is a separate step that cannot be skipped.
- **The chat remembers**: the last turns (what was asked, understood, done, and any question the assistant asked)
  are given to the reader, so "her", "that training", "again" or a one-word answer work.
- **🎤 Speech to text**: cloud (Gemini 3.1 Flash Lite on OpenRouter) → local whisper small (faster-whisper,
  openai-whisper, whisper.cpp or an OpenAI-style server) → voice note in the log; the transcript goes into the box
  to check before sending. Setup: [docs/AI_MODES.md](docs/AI_MODES.md#6-setting-up-speech-to-text).
- **A supervisor can run the operation by talking to the assistant**: onboard a new volunteer, change a profile,
  grant a skill, verify a certificate, record a training result, say who came or went home, mark a task done,
  record a delivery, close an incident, switch the autopilot. Actions that record a fact or decision only a person
  can give run **on behalf of that supervisor** and only when a supervisor asked (never the autopilot). All tools:
  [docs/AI_TOOLS.md](docs/AI_TOOLS.md) (generated from the code).
- **The assistant is on every screen**: the ✦ button in the bottom-right corner (or Ctrl+K) opens a chat bar at the
  bottom, with the same pipeline, conversation, microphone and approvals as the Assistant page.
- Tools never show contact or health data (redacted person view). Contact details a supervisor gives while
  onboarding are stored but not repeated; health data (blood type, allergies) is accepted only in the person's form.
  With a cloud model, anything typed in the chat reaches that provider: use the local (offline) model for sensitive
  conversations.
- **One request = one decision.** Everything planned for one message is shown as one plan on *Approvals*: untick
  what you don't want, press *Approve selected* (each step is checked by the rules again when it runs, and receives
  the ids created by the steps before it) or *Reject whole plan*.
- **Why did the AI do that?** *Settings → 🧭 AI decision log* (`/ai/runs`, also the *Why?* link on every
  proposal) shows, for every request: what the model understood, how each name was matched (with scores), what the
  decision models chose (with alternatives and who was excluded and why), the plan, the database facts and the
  verifier's verdict, and which policy rule decided. Runs with proposals are sealed: the SHA-256 of the
  trace is written into the hash-chained log, and the page shows whether the trace still matches. Each trace can be
  downloaded as JSON. Hidden "thinking" is off by default; if you turn it on (`LLM_THINKING=on`) and the provider
  returns it, it is stored in the trace too.
- **Autopilot is the default.** Low- and medium-risk actions (swaps, call-outs, new incidents, reservations) run by
  themselves when the verifier approves; if the verifier is unreachable, the code rules alone decide, so work never
  stalls (the decision log marks these "guard only"). High risk (opening a site) always waits. The header switch
  turns everything to **manual** in one click: then every AI action waits for a supervisor, as one plan per request.
- **Verifier without an OpenRouter key.** If no model named for the verifier has a key, the planner's model is used
  as a last resort; *Settings* marks it as *fallback*. A same-family verifier is a weaker checker than another family.

Details, formulas and limits: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). AI modes and fallbacks:
[docs/AI_MODES.md](docs/AI_MODES.md). Staffing decisions:
[docs/DECISION_TREE.md](docs/DECISION_TREE.md). Demo script and scenario options:
[docs/DEMO.md](docs/DEMO.md). Deferred features (communication input channels and more): [FUTURE.md](FUTURE.md).

## Datasets

Full description in [docs/DATASETS.md](docs/DATASETS.md).

| Data | Source | Licence | Used for |
|---|---|---|---|
| Punkty schronienia w Polsce (refuge points), KG PSP | [dane.gov.pl dataset 28058](https://api.dane.gov.pl/1.4/datasets/28058) · file [gdziesieukryc.pl/PS_XML/punkty_schronienia.csv](https://gdziesieukryc.pl/PS_XML/punkty_schronienia.csv) | CC BY 4.0 | Map, shelter selector, site activation, overflow search |
| Voivodeship outlines | [Natural Earth](https://www.naturalearthdata.com/) admin-1, 1:10m, simplified | Public domain | Offline background map |
| Demo scenario (people, stock, shifts, log) | Written for this project, synthetic | — | Demo and tests; all people are fictional |
| Consumption and fatigue parameters | Sphere Handbook water standard; EU Working Time Directive 2003/88/EC as a reference | — | Forecast model and default limits (configurable) |

## Tests

```bash
pytest          # 80 tests: services, fatigue rules, inventory, the pipeline with a scripted model (names,
                # decision models, Hungarian, plan dependencies, memory, parser), guard, verifier, policy,
                # reporter citation checks, PDF/CSV, web, speech fallback, ACP and MCP over stdio
```

## Project layout

```
lacznik/
  services/     domain logic: people, fatigue & shifts, inventory, projects & sites, shelters, reports, situation
  ai/           pipeline: understand · intents · resolve · decide · plan · answer; proposals (policy table),
                verify, tools, rules (decision tree), reporter, autopilot, trace, llm (providers, failover)
  services/speech.py  speech to text chain
  web/          FastAPI app, Jinja templates, static (CSS, map/chat/voice JS, Leaflet)
  acp_agent.py  ACP stdio agent for JetBrains Air
  mcp_server.py MCP stdio server
  seed.py       demo scenario
  schema.sql    database schema
data/shelters/  offline PSP snapshot
docs/           architecture, AI modes, tools (generated), decision tree, pitch, datasets, demo
tests/
```

## Credits and licences

- Inspired by [Sahana Eden](https://github.com/sahana/eden) (MIT): its module structure (organizations, human
  resources, volunteers, projects, inventory, assets, shelters) shaped our data model. No Eden code is used.
- Third-party: FastAPI (MIT), Starlette, Uvicorn, httpx (BSD-3-Clause), Jinja2, segno (BSD), python-multipart
  (Apache-2.0), agent-client-protocol SDK (Apache-2.0), fpdf2 (LGPL-3.0, used unmodified as a library),
  Leaflet 1.9.4 (BSD-2-Clause, bundled in `lacznik/web/static/vendor/leaflet`), DejaVu fonts (Bitstream Vera
  licence, bundled), tzdata (Apache-2.0). Map tiles when online: © OpenStreetMap contributors.
- Shelter data © Komenda Główna Państwowej Straży Pożarnej, CC BY 4.0.

Project under [MIT Licence](./LICENCE).

# Łącznik — AI crisis coordination that keeps working offline

**Best Hacking League 2026 · AI challenge "Lokalni agenci: Modele Odporne na Kryzys"**
Submission by **42warsaw** team **The Beatles**:
- @joleksia: Jakub Oleksiak (leader)
- @zogorzeb: Zofia Gorzęba (thinking)
- @esyaman: Esat Yaman (muscles)

> **Po polsku w skrócie.** Łącznik to system koordynacji schronień, personelu, wolontariuszy i zapasów
> inspirowany Sahana Eden, ale zbudowany od zera wokół zespołu agentów AI. Główny model planuje, a dwa
> niezależne modele innych rodzin oraz reguły w kodzie weryfikują każdą zmianę, zanim cokolwiek się stanie.
> Działa na jednym laptopie, telefony personelu łączą się przez lokalną sieć Wi-Fi, a gdy zniknie chmura,
> przełącza się na model lokalny albo na deterministyczne reguły — nadal zamienia dyżury przemęczonych
> wolontariuszy, rezerwuje wodę i powiadamia ludzi. Silnik jest dostępny w JetBrains IDE (Air) przez ACP
> oraz w przeglądarce. Mapa pokazuje 87 806 oficjalnych punktów schronienia PSP z całej Polski.

![Dashboard](docs/screenshots/dashboard.png)

## What it does

| Area | Features |
|---|---|
| **Organization** | Organization tree → clusters (functional sectors, as in the UN cluster approach) → teams with leaders |
| **People** | Staff and volunteers; personal data incl. emergency contact, address, phone, driving licence, blood type, allergies, languages; role-based access (admin / staff / volunteer) |
| **Skills & trust** | Skills with levels and expiry; certificates verified **only by human staff**; trainings created by staff — marking a participant *passed* grants the skill automatically |
| **Volunteers & fatigue** | Check-in/out, self-reported fatigue, a fatigue score (0–100) with the reason, **dynamic shift re-arranging**: the system detects shifts that would break limits and swaps in the best rested, qualified person |
| **Projects** | Operations with tasks (computed priority), shelter sites, status updates, communication log |
| **Logistics** | Warehouses, stock lots with expiry (FEFO), transfers, reservations, priority allocation when stock is short, consumption forecasts (hours of supply left), assets incl. generators with live fuel runtime |
| **Map** | All 87,806 PSP refuge points from gdziesieukryc.pl data, filters, offline outline map; attach a point to a project, assign a team and stock, record occupancy |
| **Reports** | PDF and CSV (ZIP) per project: AI summary where every sentence cites log entries, communication log, task log, status updates, resource status, log-chain check |
| **AI** | Router + 4 domain agents (people, logistics, operations, reports), deterministic guard, 2 independent verifier models, autonomy policy, autopilot, rule mode without any model |
| **Resilience** | Hash-chained log ("black box"), automatic versioned backups, provider failover cloud → local → rules, phones on a local network without Internet |
| **Languages** | Polish, English, Ukrainian, Russian (UI, notifications, agent answers) |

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

Open `http://127.0.0.1:8000`, log in with any demo account (**PIN 1234**), e.g. *Ewa Zielińska* (admin),
*Tomasz Wójcik* (shelter manager) or *Ołeh Kowalenko* (volunteer). Phones on the same Wi-Fi open the
LAN address printed by `serve` (also shown as a QR code on the dashboard).

Without any API key everything works in **rule mode**. Add keys to `.env` to enable the agents, then check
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

## Cloud now, local later: same code

All providers speak the OpenAI-compatible `/chat/completions` API with `tools`, so switching is a change in
`.env`. Each role is a failover chain:

```ini
LLM_PLANNER=openrouter:z-ai/glm-5.2,zai:glm-5.2,ollama:qwen3:8b
LLM_VERIFIER_1=openrouter:qwen/qwen3.8-27b,ollama:llama3.1:8b
LLM_VERIFIER_2=openrouter:deepseek/deepseek-v4.1-flash,ollama:gemma3:4b
```

| Provider | Base URL | Key |
|---|---|---|
| `zai` (GLM) | `https://api.z.ai/api/paas/v4` (Coding Plan: `…/api/coding/paas/v4`) | `ZAI_API_KEY` |
| `openrouter` | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` |
| `ollama` / `lmstudio` / `llamacpp` | localhost | none |
| `custom` | `CUSTOM_BASE_URL` (vLLM, LiteLLM …) | `CUSTOM_API_KEY` |

Reasoning models (GLM 5.x thinks by default) spend hidden tokens before the visible answer, and those tokens
count against the output limit. `LLM_THINKING=off` (default) switches thinking off where the provider allows it
(Z.ai: `thinking.type=disabled`, falling back to `reasoning_effort=low` for models that refuse; OpenRouter:
`reasoning.effort=low`). Cut-off answers are retried automatically with a larger budget.

The challenge allows cloud models for hardware reasons when the solution could run as required with enough
budget: here the local path is the same code with a different `.env`, and rule mode keeps the core working even
with no model at all.

## How the agents check each other

```
request / autopilot alert
  └─► router (planner model) ─► 1–2 domain agents: people · logistics · operations · reports
        read tools → facts from SQLite          write tools → PROPOSALS (nothing changes yet)
                                                   │
         guard (code: skills, fatigue limits, stock, permissions, duplicates) ──► blocked
                                                   │ passed
         verifier 1 (other model family)  ‖  verifier 2 (third family) — fresh DB facts, independent
                                                   │ a rejection → one revision round by the agent
         autonomy policy: manual | assisted | auto ─► executed · waiting for a human · rejected
                                                   │
                     hash-chained log (every decision, every verdict) → reports cite [#id]
```

- Verifiers come from **different model families** because a model judging its own output tends to favour it
  ([Panickssery et al., NeurIPS 2024](https://arxiv.org/abs/2404.13076)); they receive facts pulled from the
  database by code, not the planner's summary of them.
- Multi-agent systems fail in recognisable ways (specification, inter-agent misalignment, missing verification;
  [Cemri et al., 2025](https://arxiv.org/abs/2503.13657)). Here agents have narrow tool sets, hard rules live in
  code, and verification is a separate step that cannot be skipped.
- **Agents plan, assign and notify; humans record physical facts** (a delivery, a refuel, a check-out). Skills,
  certificates and training results can only be granted by a human staff member.
- Personal contact and health data never reach a model: tools return a redacted person view.
- **One request = one decision.** Everything the agents propose for one message is shown as one plan on
  *Approvals*: untick what you don't want, press *Approve selected* (each step is checked by the rules again when
  it runs) or *Reject whole plan*. Agents may make at most `LACZNIK_MAX_PROPOSALS` (default 6) proposals per request
  and must combine items (one delivery task lists all supplies).
- **Why did the AI do that?** *Approvals → 🧭 AI decision log* (`/ai/runs`) shows, for every request: which agents
  were chosen and why, each fact the agent read, what it proposed with its stated reason, the database facts and
  verdicts of both verifiers, and which policy rule decided. Runs with proposals are sealed: the SHA-256 of the
  trace is written into the hash-chained log, and the page shows whether the trace still matches. Each trace can be
  downloaded as JSON. Hidden "thinking" is off by default; if you turn it on (`LLM_THINKING=on`) and the provider
  returns it, it is stored in the trace too.
- **Verifiers without an OpenRouter key.** If no model named for a verifier has a key, the default chain's
  configured models are used (with only a Z.ai key: `glm-4.7` and `glm-5.1`), and as a last resort the planner's
  model; *Settings* marks these as *fallback*. Same-family verifiers are weaker checkers than other families.

Details, formulas and limits: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Demo script and scenario options:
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
pytest          # 48 tests: services, fatigue rules, inventory, AI pipeline with a scripted model,
                # verifier disagreement, guard, rule mode, reporter citation checks, PDF/CSV, web, ACP over stdio
```

## Project layout

```
lacznik/
  services/     domain logic: people, fatigue & shifts, inventory, projects & sites, shelters, reports, situation
  ai/           llm (providers, failover), tools, agents, verify, proposals (policy), rules, reporter, autopilot
  web/          FastAPI app, Jinja templates, static (CSS, map/chat JS, Leaflet)
  acp_agent.py  ACP stdio agent for JetBrains Air
  seed.py       demo scenario
  schema.sql    database schema
data/shelters/  offline PSP snapshot
docs/           architecture, datasets, demo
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

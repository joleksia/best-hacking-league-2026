# How Łącznik decides: AI modes and the fallbacks

The assistant uses a language model for two things only: **reading** a message (turning it into a structured
intent with names) and **phrasing** answers. Choosing people, shifts, quantities and whether something may run is
done by code (decision models, the guard, the policy table), the same in every mode. So when the models go away,
only the reading gets weaker; the decisions stay identical.

| Mode | Who reads the message | Who decides | Who checks | Header pill |
|---|---|---|---|---|
| **Cloud AI** | GLM-5.2 (Z.ai) | decision models (code) | guard + verifier Qwen3.8-27B (OpenRouter, another family) + policy | blue *Cloud* |
| **Local AI (offline)** | Qwen3 8B on Ollama, this laptop | decision models (code) | guard + the same Qwen3 8B as verifier + policy | blue *Local* |
| **No model** | deterministic parser (common commands) | decision models (code) | guard; every plan waits for a human (`dr_parser_confirm`) | amber *Rules* |

The **autopilot never needs a language model**: alerts are structured data and the fixes come from the decision
models (staffing decision tree, Hungarian shift filling, supply forecast). When a verifier is reachable it gives a
second opinion; when not, the guard decides. Speech to text has its own chain: cloud → local whisper → voice note.

## 1. Which reader handles the message

```mermaid
flowchart TD
    R["Message<br/>(chat, 🎤 transcript, JetBrains IDE via ACP, MCP client)"] --> F{"Rule mode chosen<br/>in Settings?"}
    F -- yes --> P0
    F -- no --> C{"Cloud reader answers?<br/>Z.ai GLM-5.2"}
    C -- yes --> CLOUD["Intent from the cloud model"]
    C -- "no (offline, error, 'no cloud' switch)" --> L{"Local reader answers?<br/>Ollama qwen3:8b"}
    L -- yes --> LOCAL["Intent from the local model"]
    L -- no --> P0["Intent from the parser<br/>(fixed patterns)"]
    CLOUD --> PIPE["The same pipeline (section 2)"]
    LOCAL --> PIPE
    P0 --> PIPE
```

A model that fails is skipped for a while (60 s after a timeout, 30 s after other errors, 5 min after 401/403/404),
so the next message goes straight to the next reader.

## 2. One message, end to end

```mermaid
flowchart TD
    I["Intent: kind act / ask / chat<br/>actions with NAMES, no ids"] --> K{"kind"}
    K -- chat --> CH["Short reply, nothing changes"]
    K -- ask --> Q["Code runs the read tools for the topics<br/>(fatigue, stock, a person, a shift…)"] --> QA["Model phrases the facts only<br/>(no model: computed summary)"]
    K -- act --> RS["RESOLVE names → records<br/>ambiguous / unknown → a question, never a guess"]
    RS --> DM["DECIDE empty slots<br/>hard constraints → score → Hungarian<br/>person's shift · qty for 24 h · warehouse"]
    DM --> PL["PLAN steps + dependencies<br/>reasons written by code"]
    PL --> G{"Code guard"}
    G -- violation --> X["Blocked"]
    G -- passed --> V["Verifier (another model family):<br/>does each step match the request?<br/>facts straight from the database"]
    V --> POL["Policy decision table (section 3)"]
    POL --> OUT["Executed · waiting for a supervisor (one plan per request) · rejected"]
    OUT --> LOG["Hash-chained log + signed decision trace"]
```

## 3. The policy decision table

First matching row wins; the rule code is shown in the decision log.

```mermaid
flowchart TD
    S["Step"] --> D0{"Depends on a step that<br/>waits / did not run?"}
    G -- yes --> H{"Supervisor's own command?<br/>(they named the action and every name)"}
    H -- yes --> HV{"Verifier says<br/>misread?"}
    HV -- no --> HX["Executed at once<br/>dr_human_command"]
    HV -- yes --> HW["Waits for confirmation<br/>dr_misread"]
    H -- "suggestion after a command" --> SW["Waits for a yes<br/>dr_suggestion"]
    D0 -- waits --> WD["Waits<br/>dr_waits_for_step"]
    D0 -- "did not run" --> BD["Blocked<br/>dr_step_failed"]
    D0 -- "no / done" --> G{"Guard passed?"}
    G -- no --> B1["Blocked<br/>dr_guard"]
    H -- "no: the AI chose" --> VR{"Verifier"}
    VR -- reject --> J["Rejected<br/>dr_verifier_reject"]
    VR -- uncertain --> W1["Waits<br/>dr_doubt"]
    VR -- "approve / unreachable" --> PR{"Read by the parser<br/>(no model)?"}
    PR -- yes --> W0["Waits<br/>dr_parser_confirm"]
    PR -- no --> M{"Autopilot on?"}
    M -- "no (manual)" --> W2["Waits<br/>dr_manual"]
    M -- yes --> RK{"Risk allowed?<br/>low + medium; high = opening a site"}
    RK -- no --> W3["Waits<br/>dr_risk_needs_human"]
    RK -- yes --> AP{"Verifier approved?"}
    AP -- yes --> E1["Executed<br/>dr_verified"]
    AP -- unreachable --> E2["Executed on code rules<br/>dr_guard_only / dr_rules_offline"]
```

## 4. The autopilot (no language model)

```mermaid
flowchart TD
    A1["Every 5 min, every active incident:<br/>alerts from the database"] --> A2{"Anything changed?"}
    A2 -- no --> Z["Nothing to do"]
    A2 -- yes --> A3["Decision models (ai/rules.py + ai/decide.py)"]
    A3 --> T1["Staffing decision tree (DECISION_TREE.md):<br/>relieve red · swap before a limit ·<br/>fill short shifts (Hungarian) · ask for volunteers"]
    A3 --> T2["Supplies under 24 h → reserve<br/>(quantity from the forecast, warehouse with stock)"]
    A3 --> T3["Urgent task → best eligible person;<br/>nobody qualified → short training"]
    A3 --> T4["Site almost full → nearest PSP refuge points"]
    T1 --> G["Guard → verifier (if reachable) → policy"]
    T2 --> G
    T3 --> G
    T4 --> G
    G --> L["Log + decision trace"]
```

Without any model you lose free-text understanding beyond the parser's patterns (it still reads "zamień Annę na
Ołeha", "Kacper nie przyszedł", "uzupełnij dyżury", "pożar … potrzebujemy 10 wolontariuszy") and answers in natural
language. You keep every decision, limit, swap, reservation, alert, report, the map, approvals and the IDE slash
commands.

## 4b. Speech to text

```mermaid
flowchart LR
    MIC["🎤 browser (any recorder → 16 kHz WAV)"] --> C1{"Cloud: Gemini 3.1 Flash Lite<br/>(OpenRouter, audio input)"}
    C1 -- text --> BOX["Text in the chat box:<br/>check, edit, send"]
    C1 -- "offline / no key / error" --> C2{"Local whisper small<br/>(faster-whisper · openai-whisper ·<br/>whisper.cpp · OpenAI-style server)"}
    C2 -- text --> BOX
    C2 -- "not installed / error" --> VN["Voice note saved in the incident log<br/>(supervisors can play it), person types"]
```

## 5. Setting up the local (offline) step

```bash
# on the laptop, once, while online (https://ollama.com)
ollama pull qwen3:8b      # reader and verifier for offline mode
```

Nothing else is needed: the local model is added at the end of every chain automatically. Offline, the reader
and the verifier are the same Qwen3 8B, so the check is a self-check against fresh database facts (weaker than a
model from another family); the decisions and the guard are code and do not change. An 8B model is enough because
it only has to fill a JSON intent with names it can copy from the list of known records: no tool calling, no ids. In `.env`:

```ini
# LLM_OFFLINE_MODEL=ollama:qwen3:8b       # default; 'off' disables the local step
# LLM_OFFLINE_VERIFIER=ollama:qwen3:8b    # default (same model as the planner); 'off' disables it
# OLLAMA_BASE_URL=http://localhost:11434/v1
# OLLAMA_API_KEY=                         # only for an Ollama server behind a proxy or other auth;
#                                         # a local Ollama ignores the key
# LACZNIK_LOCAL_LLM_TIMEOUT=180           # seconds; an 8B model on a laptop CPU is slow
```

Qwen3 thinks by default; Łącznik sends `reasoning_effort: "none"` to Ollama's OpenAI-compatible endpoint when
`LLM_THINKING=off` (the default), and repeats the request without it if a server rejects the field. Check everything
with `python -m lacznik doctor`; the *Settings* page lists each model with its state and marks the local step.

**Demo:** the *no cloud* switch in Settings (or pulling the network cable) makes the header pill go from *Cloud* to
*Local*; stopping Ollama as well makes it go to *Rules*. The work keeps going in all three.

## 6. Setting up speech to text

```ini
STT_CLOUD=openrouter:google/gemini-3.1-flash-lite   # uses OPENROUTER_API_KEY; 'off' disables
STT_LOCAL=auto            # tries faster-whisper, then openai-whisper (model STT_LOCAL_MODEL), then whisper.cpp
STT_LOCAL_MODEL=small
# STT_LOCAL=whispercpp:http://127.0.0.1:8080          # a whisper.cpp server (POST /inference)
# STT_LOCAL=openai:http://127.0.0.1:8000/v1@whisper-small   # any OpenAI-compatible transcription server
```

`pip install faster-whisper` (or `openai-whisper`) makes the in-process engine available; the "no cloud" switch skips
the cloud step. Browsers allow the microphone only on https or localhost: phones on the local network over http get
their own recorder app instead (the button opens it), and the result goes through the same chain. Settings shows the
chain in order.

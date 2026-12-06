# Compliance check: hackathon rules and the AI task

Checked on 6 Dec 2026, ~01:30 CET, against the official AI task ("Lokalni agenci: Modele Odporne na Kryzys",
Zadanie-AI.pdf) and the BHL 12 rulebook (Regulamin, in force from 9 Nov 2026), as summarised in the project docs
`ai-task-brief.md` and `rules-digest-and-raw-ideas.md`. Re-read the original PDF for anything that decides points.

Status: **OK** = met, with evidence. **PARTIAL** = met in the design, not yet proven on the real laptop.
**RISK** = can cost points or disqualification if not fixed. Priority of the action: [H] / [M] / [L].

---

## 1. AI task: must-haves

| Requirement | Status | Evidence | Action |
|---|---|---|---|
| Working prototype of a local AI agent or simple multi-agent system, autonomous on a laptop, no Internet | **PARTIAL** | Runs fully offline in rule mode (parser + decision models + autopilot); local model step configured (`llm.py:122` `offline_spec`, default `ollama:qwen3:8b`) | [H] TODO H7: run one command with Wi-Fi off on the local model, measure time |
| Local LLM (Ollama, LM Studio, llama.cpp) | **PARTIAL** | Providers `ollama`, `lmstudio`, `llamacpp` in `llm.py:26–40`; default chain is cloud-first | [H] H7; set `OLLAMA_CONTEXT_LENGTH=8192`; say "cloud for hardware reasons" in the pitch |
| More than chat: tool calling, local data, multi-step reasoning | **OK** | 58 tools on SQLite (22 read, 36 write), plans with dependent steps (`plan.py`, `proposals.substitute`), decision models, MCP server | — |
| Agent core speaks ACP over stdio, `~/.jetbrains/acp.json`, runnable and testable in JetBrains Air | **PARTIAL** | `acp_agent.py` (official SDK 1.1.0); `python -m lacznik install-acp` writes `~/.jetbrains/acp.json`; protocol answered `initialize`, `session/new`, `session/prompt` in a cloud test | [H] TODO H8: click through Air on the Mac |
| Own UI allowed if on the same engine/DB | **OK** | Web app, ACP and MCP call the same `pipeline.run` and database | — |
| External (cloud) solutions allowed for hardware reasons; say so | **OK if said** | One OpenAI-compatible client; cloud → local is a `.env` change | [H] put the sentence on slide 5 and in the pitch |
| Documentation names the dataset(s) | **OK** | `docs/DATASETS.md`: PSP refuge points (87,806, CC BY 4.0, data 2026-10-24), voivodeship outlines, synthetic people; organisers' suggested datasets listed as not used | — |

## 2. AI task: suggested extensions (all six are implemented)

| Extension | Status | Where |
|---|---|---|
| Black-box audit log | **OK** | `logbook.py` (SHA-256 chain), `verify`, `tamper` |
| Forced citations of sources | **OK** | report sentences cite log ids `[#id]`, checked by code and a verifier (`reporter.py`) |
| Automatic versioned backups | **OK** | every 30 min, newest 30 kept (`autopilot.py:168`, `db.py:245`) |
| Extra tools via MCP | **OK** | `python -m lacznik mcp`, `mcp.json.example` |
| Offline voice (Whisper.cpp) or local VLM | **OK** (voice) | `services/speech.py`: cloud → whisper.cpp / faster-whisper → voice note |
| Operator approval via ACP `session/request_permission` | **OK** | `acp_agent.py:223–234` |

Say this on slide 6: „Wszystkie sześć sugerowanych rozszerzeń jest zaimplementowanych.”

## 3. Judging criteria: where we stand

| Criterion | Weight | Strength | Gap | Fix |
|---|---|---|---|---|
| Creativity / innovation | 30 % | neuro-symbolic split, names not ids, Hungarian, cross-family verifier, cited report, MCP | the live pipeline is hidden in Settings | IDEAS §1.5 live pipeline strip [M] |
| Fit to theme | 20 % | 3-step fallback ladders, 4 languages, voice, autopilot | offline answers to questions are generic | TODO M1 [M] |
| Practical use | 20 % | 1 + 1 model calls per command, 82 tests, one laptop + phones on LAN | local latency unknown | TODO H7 [H] |
| Design and ease of use | 20 % | plans in plain language with "why", trace, floating assistant | 12-link nav, stale texts, raw log on dashboard | TODO H3, H4, H5, H9, M6 [H] |
| Completeness | 10 % | ACP + MCP + web on one engine, generated tool docs, datasets doc | Air not clicked through; Docker image incomplete | TODO H8 [H], M8 [M] |

## 4. Rulebook

| Rule | Status | Evidence / note | Action |
|---|---|---|---|
| §3.2 everything built during the event (12:00 5 Dec – 12:00 6 Dec) | **OK** | First real code commit 18:43 on 5 Dec; the two commits at 11:58–11:59 contain only `.gitignore`, `LICENCE` and a 13-line README stub | [M] be ready to say this if asked |
| §3.2b GenAI coding tools allowed; team must explain and defend everything | **OK if studied** | This `study/` folder | [H] everyone does the 90-minute path in `STUDY_GUIDE.md` |
| §3.5 repo link to the organiser within 2 h of the start | **check** | Task sheet: e-mail by 14:00 Sat to the address in the PDF, subject `[BHL][AI][team]` | [H] confirm it was sent |
| §3.6 complete docs + final code in the repo by the end; later commits ignored | **RISK** | 55 modified + 20 new files are not committed; GitHub `master` lacks the new AI layer | [H] TODO H1 + H2 now |
| §4.3 working, testable prototype; free public hosting "if possible" | **OK / optional** | Runs locally with one command; Docker exists but image lacks the data folder | [L] hosting only if time is left |
| §4.4 public models / commercial APIs OK; no non-public models or datasets made before the start; organiser pays nothing | **OK** | GLM-5.2 (Z.ai), Qwen (OpenRouter), Qwen3 8B (Ollama), Gemini Flash Lite (STT), public PSP data | — |
| §5.3 pitch max 5 min, Polish | **OK** | `PITCH_TALKING_POINTS.md` script is timed to 5:00 | [H] rehearse 3× |
| Task sheet: slides by 11:45 Sun | **open** | — | [H] TODO H10 |
| Secrets not in the repo | **OK** | `.env` is ignored (`.gitignore:258`), runtime DBs and voice notes ignored | keep `git status` clean before pushing |

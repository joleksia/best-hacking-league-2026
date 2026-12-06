# TODO until the code freeze (Sun 6 Dec, 12:00)

Checked on the team's working copy at ~01:30 CET. Every item says **why**, **where**, **done when**, and a rough
**effort** (rough guess, not measured). Owners: **A** = AI/backend, **B** = UI/frontend, **C** = pitch/demo/docs.
Change the letters to names.

Priority: **[H]** = do before 12:00 or it costs points or the demo. **[M]** = do if time is left after all [H].
**[L]** = after the hackathon; mention as "next steps" only.

Deadlines: **11:45** slides by e-mail (subject `[BHL][AI][team name]`) · **12:00** last commit counts · 12:00–13:00
pre-eliminations (presentation + code) · 13:30 finals (5 min pitch + 3 min Q&A, Polish).

---

## Suggested timeline

| Time | Who | What |
|---|---|---|
| now (01:30) | A | **H1 + H2**: commit, push, merge. 20 min. Then sleep. |
| 08:00–08:30 | all | read `START_HERE.md`; split items |
| 08:30–10:00 | B | H3, H4, H5, H9 (UI quick wins) |
| 08:30–10:00 | A | H7, H8 (live models, ACP in Air), then M1 |
| 08:30–10:00 | C | H6 (demo that works), H10 slides, H11 numbers |
| 10:00–10:30 | all | merge, `pytest`, click through the demo once |
| 10:30 | all | **feature freeze**: only fixes from here |
| 10:30–11:30 | all | 3 timed pitch rehearsals + Q&A drill (`STUDY_GUIDE.md` §5) |
| 11:45 | C | slides sent |
| 11:50 | A | final `pytest`, push to `master`, check GitHub shows the newest commit |

---

## [H] HIGH — must do

### H1. Commit and push the local work now — owner A — 5 min
- **Why:** 55 modified + 20 untracked files exist only on one laptop (branch `dev-esyaman-ai-mvp`). GitHub does
  not have `ai/pipeline.py`, `understand.py`, `decide.py`, `plan.py`, `resolve.py`, `mcp_server.py`,
  `services/speech.py`, `docs/PITCH.md`. A crashed laptop = the whole AI layer lost. The rules ignore anything
  committed after the end.
- **How** (run in your own Terminal on the Mac, not through a remote shell):
  ```bash
  cd ~/Desktop/best-hacking-league-2026
  git status --short | head          # .env must NOT appear (it is ignored; check)
  git add -A
  git commit -m "AI layer rebuild: model reads, code decides; MCP server; speech to text; incidents as projects"
  git push origin dev-esyaman-ai-mvp
  ```
- **Done when:** GitHub branch `dev-esyaman-ai-mvp` shows `lacznik/ai/pipeline.py`.

### H2. Merge into `master` and fix the one known conflict — owner A — 15 min
- **Why:** GitHub `master` has PR #2 (Docker, Makefile, `install-acp --docker`) that the local branch does not
  have. The jury will open the default branch.
- **Known conflict:** `lacznik/__main__.py`. Master adds `--docker` to `install-acp` (and `import shutil`);
  local adds `cmd_mcp` and the `mcp` sub-command. **Keep both.** Other files PR #2 touched (README, .env.example,
  .gitignore, FUTURE.md, docs/*) may also conflict: keep the local (newer) text, then re-add the Docker section to
  the README.
  ```bash
  git fetch origin
  git checkout master && git pull origin master
  git merge dev-esyaman-ai-mvp
  # fix conflicts, then:
  python -m pytest -q && python -m pyflakes lacznik tests
  git commit && git push origin master
  ```
- **Done when:** `master` on GitHub has both `Makefile` and `lacznik/ai/pipeline.py`; tests green.

### H3. Fix the login screen label `role_admin` — owner B — 2 min
- **Why:** the first screen the jury sees shows the raw key `role_admin` on the Ewa Zielińska button (the admin
  role was removed on 5 Dec).
- **Where:** `lacznik/web/templates/login.html:26` → replace `'role_admin'` with `'role_supervisor'`.
- **Done when:** the quick-login button reads "Koordynator" (or the PL label of `role_supervisor`).

### H4. Replace the stale "Jak to działa" panel and the assistant intro — owner B — 20 min
- **Why:** the assistant page still describes the **old** design: "Router wybiera agentów… Agenci czytają fakty
  narzędziami…" and "Jestem zespołem agentów AI (ludzie, logistyka, operacje, raporty)". This contradicts the pitch
  ("Model czyta. Kod decyduje."). A juror who reads the screen will catch it.
- **Where:** `lacznik/i18n_ui.py:704` (`assistant_intro`) and `:732` onward (`hiw_1` … `hiw_5`), 4 languages each.
- **New text (PL):**
  1. Model językowy czyta wiadomość i zamienia ją na formularz z nazwami — bez identyfikatorów i bez wyborów.
  2. Kod dopasowuje nazwy do rekordów; gdy są niejasne, pyta.
  3. Modele decyzyjne wybierają ludzi i ilości: twarde limity → ocena → algorytm węgierski.
  4. Strażnik w kodzie i weryfikator z innej rodziny modeli sprawdzają każdy krok.
  5. Autopilot wykonuje sam tylko to, na co pozwala tabela decyzyjna; reszta czeka na Ciebie. Wszystko trafia do dziennika.
- **Intro (PL):** "Czytam polecenia po polsku, angielsku, ukraińsku i rosyjsku. Decyzje podejmuje kod według
  stałych reguł, a każdy krok sprawdza strażnik i niezależny model. Zapytaj np. kto jest najbardziej zmęczony."
- **Done when:** no page mentions "router" or "agenci"; `pytest` green.

### H5. Dashboard "weryfikatory: X/2" — owner B — 2 min
- **Why:** only one verifier exists since 5 Dec; "/2" is hardcoded.
- **Where:** `lacznik/web/templates/dashboard.html:27` → `{{ ai.verifiers }}/1`, or drop the count.

### H6. Make the demo script match reality — owner C (+A) — 30 min
- **Why (tested):** on `serve`, the autopilot fixes the seeded problems within seconds. After that:
  - "Znajdź zastępstwo za Annę" → "Ta osoba nie ma teraz ani później żadnego dyżuru." (Anna was already swapped).
  - "Kacper nie przyszedł" → blocked with the **English** message "the person is not assigned to that shift"
    (Kacper Mazur has no shift in the seed at all).
- **On a fresh database with no autopilot run, in rule mode, these work (tested):**
  | Sentence | Result |
  |---|---|
  | "Zamień Annę Kowalską na Ołeha Kowalenko" | plan #1, waits for approval (parser) |
  | "Znajdź zastępstwo za Annę" | plan, Ołeh Kowalenko 79.4/100, reason shown |
  | "Pożar przy ul. Puławskiej 120, potrzeba 6 wolontariuszy" | new incident = new project, call-out of 6, waits |
  | "Popraw dyżury" | 2 swaps (Michał → Wiktor 66.1, Anna → Ołeh) with limit reasons, wait |
  | "Sprawdź zapasy wody" | reservations 222 L water + 18 rations for shelter A, 24 h forecast reason, wait |
  | "Michał Piotrowski nie przyszedł" | attendance no-show plan, waits (he has a shift now) |
  | "Kto jest najbardziej zmęczony?" | answers, but only a general situation summary (see M1) |
- **Pick one demo plan:**
  - **Plan A (recommended): autopilot as the hero.** `python -m lacznik reset`, start `serve`, wait 10 s, open
    **Decyzje**: show the autopilot already swapped Anna → Ołeh and why (trace). Then use the incident sentence and
    the manual swap of somebody else for the live part.
  - **Plan B: manual first.** Before the slot: `reset`, log in, switch the header to **✋ ręczny** at once, then do
    the sentences live and switch autopilot on at the end.
  - Replace "Kacper nie przyszedł" with a person who has a shift now (check `/projects/2/shifts` before the slot),
    e.g. "Michał Piotrowski nie przyszedł" (his generator shift starts at the hour of the last `reset`).
  - Rule-mode plans (no model) always wait for a click on **Zatwierdzenia/Decyzje**; show that click on stage.
- **Update** `docs/DEMO.md` and `docs/PITCH.md` §4 to the chosen sentences. Rehearse on the real laptop.

### H7. Live test of the understanding step with real models, and prove the local model — owner A — 45 min
- **Why:** the task's must-have is a **local LLM**. The new pipeline has only been tested with a scripted fake
  model. The understanding prompt is ~3,200 tokens and asks for up to 2,500 output tokens.
- **How:**
  1. Ollama: start with a larger context, or the prompt is cut from the front:
     `OLLAMA_CONTEXT_LENGTH=8192 ollama serve`, then `ollama pull qwen3:8b`.
  2. `python -m lacznik doctor` → every configured model answers.
  3. In `.env` (by hand; never commit it): `LLM_PLANNER=zai:glm-5.2`, `LLM_REPORTER=zai:glm-5.2`,
     `LLM_VERIFIER_1=openrouter:qwen/qwen3.8-27b`.
  4. Run the H6 sentences with the cloud on, then with **Symuluj brak chmury** on (local Qwen reads). Open the
     trace for each: actions correct? names copied from KNOWN RECORDS? `*` slots left empty? time per message?
  5. Write down the local latency per message. You will be asked.
- **Done when:** one sentence works fully offline with the local model, and you know how long it takes.

### H8. Test the ACP agent inside JetBrains Air on the Mac — owner A — 20 min
- **Why:** 10 % of the score is "ACP stdio + acp.json in Air". The protocol answers correctly (tested in the
  cloud copy: initialize, session/new, session/prompt in rule mode), but nobody has clicked through Air yet.
- **How:** `python -m lacznik install-acp` → restart the IDE → Air tool window → agent "Lacznik" → ask
  "Jaki jest stan?" → ask for a swap → Approve in the permission dialog → `/verify`.
- **Watch for:** the IDE starts the agent without your shell environment, so keys come from `.env` only.
- **Done when:** one approved action from Air appears in the web app's Decyzje page.

### H9. Cut the navigation from 12 items to 5 + "Więcej" — owner B — 45 min
- **Why:** 20 % of the score is design and ease of use. The header has 12 links plus 6 controls; at 1440 px the last
  link is cut off; on a phone it scrolls sideways. The primary user (shelter manager) needs 5 things.
- **Where:** `lacznik/web/templates/base.html:17–36`, `lacznik/web/static/css/app.css`.
- **Target (supervisor):** `Dziś` (dashboard) · `Asystent` · `Decyzje` (with badge) · `Ludzie i dyżury` · `Zapasy`
  · `Więcej ▾` (Mapa, Projekty, Szkolenia, Organizacja, Dziennik, Ustawienia). Volunteer: `Moje` · `Asystent` · `Mapa`.
- **Keep all routes** (tests hit them). Details and a drawing: `IDEAS.md` §1.
- **Done when:** the header fits on one line at 1280 px and at 390 px shows logo + 3 icons + menu.

### H10. Slides (6) and three timed rehearsals — owner C — 2 h
- Use `PITCH_TALKING_POINTS.md`. Slides by **11:45**. Each rehearsal with a timer; stop at 4:45.
- Every teammate answers 10 random questions from `STUDY_GUIDE.md` §5 without notes.

### H11. Fix the numbers in the pitch and README — owner C — 10 min
| Claim in docs | Measured now |
|---|---|
| "77 testów" (pitch slide 5), "80 tests" (handoff) | **82 tests**: 81 pass; 1 fails only between 00:00 and 01:06 UTC (see M7) |
| tools | 58 = 22 read + 36 write; 39 actions in the model's catalog |
| verifiers | 1 (verifier 2 retired 5 Dec) |
| PSP points | 87,806 (snapshot dated 2026-10-24) |
| model calls per message | 1 understand + 1 verifier (+1 to phrase an answer) |

---

## [M] MEDIUM — do if time is left

### M1. Offline answers ignore the question — owner A — 45 min
- **Why:** in rule mode every question returns the same situation summary. "Kto jest najbardziej zmęczony?" does not
  list the most tired people. The offline moment is the hero of the pitch.
- **Where:** `lacznik/ai/answer.py:67–83`: when no model answers, format the already collected `facts` per topic
  (fatigue → top 5 with %, stock → hours left per site, shifts → short shifts) before falling back to
  `rules.chat_answer`. Add one test.

### M2. Translate guard messages — owner A — 20 min
- **Why:** guard texts like `tools_admin.py:285` "the person is not assigned to that shift" appear in English inside
  Polish answers.
- **Where:** `lacznik/ai/tools_admin.py` (and `tools.py` guards) → use `t(key, ctx.lang)`.

### M3. ACP prints the rule-mode notice twice — owner A — 10 min
- Seen in the ACP output: "ℹ Tryb reguł: …" followed by the same sentence again. `acp_agent.py` sends the mode
  event and the answer also starts with it. Remove one.

### M4. One source of truth for the score weights — owner A — 10 min
- `ai/decide.py:35` `WEIGHTS` is unused; the real weights are hardcoded in `services/fatigue.py:307–313`.
  Make `_score_candidate` read `decide.WEIGHTS` (or move `WEIGHTS` to `config.py`). Tests must stay green.

### M5. Remove leftover "agents / router" wording in code — owner A — 15 min
- `ai/rules.py:1–6` ("the same kinds of proposals the agents make"), `ai/verify.py` docstring (plural verifiers),
  `pipeline.run(agents=…, max_steps=…)` ignored parameters, `ai/agents.py` shim, `STAGES` naming.
  The jury reads code in pre-eliminations; the words should match the pitch.

### M6. Humanise the dashboard's "Ostatnie wpisy" — owner B — 30 min
- Raw machine text ("Przebieg AI rules-082150a0 [rules]: …") fills half the dashboard. Show 5 entries, one line each
  with an icon per kind, and a "Wszystkie" link to the log.

### M7. Time-of-day flaky test — owner A — 15 min
- `tests/test_core.py::test_fefo_transfer_and_expired_lots` fails when run between 00:00 and 01:06 UTC: the seed
  consumes food at "now − 1.1 h", which is still the expiry day of the "expired" lot, so FEFO uses it up.
  Fix: give the expired lot `expires_on = H − 2 days` in `seed.py:262`. Harmless at 12:00 CET, but a juror running
  `pytest` should see all green.

### M8. Docker image is incomplete — owner A — 20 min, or do not mention Docker
- `.dockerignore` excludes `data/`, so the PSP snapshot is not in the image; the Dockerfile creates a venv and
  then installs outside it; there is no `setup` step. Works only with the host `data/` mounted (the Makefile does
  that). Fix or say "Docker is for local deployment with a mounted data folder".

### M9. Never reveal the system prompt — owner A — 30 min
- From `FUTURE.md` §0. Add a prompt rule and an output check that blocks replies containing long fragments of the
  prompts. One test.

### M10. Repository tidiness — owner C — 10 min
- Move `raport-projekt-2-20261205-1929.pdf` from the root to `docs/samples/`. Better commit messages from now on.
- If asked about the two commits at 11:58–11:59 on 5 Dec (before the 12:00 start): they contain only
  `.gitignore`, `LICENCE` and a 13-line README stub.

### M11. Mobile polish — owner B — 30 min
- At 390 px: 3 header buttons wrap on the dashboard; the KPI cards take a full screen; the floating ✦ covers content.
  Make KPI cards 2 per row, move actions into one "⋯" menu.

---

## [L] LOW — after the hackathon (say "next steps")

| # | Item | Where |
|---|---|---|
| L1 | Split `web/app.py` (1,071 lines, 99 routes) into routers per screen | `lacznik/web/` |
| L2 | Split `i18n_ui.py` (107 KB) per screen, or move to JSON files | `lacznik/` |
| L3 | Break up the F/E-grade functions (`pipeline.run`, `resolve.match`, `rules.plan`, `understand.validate`, `with_parser`, `open_incident`, `decide_missing`) | see `ARCHITECTURE_MAP.md` §6 |
| L4 | Delete `ai/agents.py` and the ignored parameters | `lacznik/ai/` |
| L5 | Merge overlapping docs (README 17 KB, ARCHITECTURE, AI_MODES, DECISION_TREE, HANDOFF) into one entry doc + this folder | `docs/` |
| L6 | CP-SAT (OR-Tools) for multi-day rosters; limited-duty factor; dispatch board; Turkish UI | `FUTURE.md` |
| L7 | Expiry dates in local time (Poland is UTC+1), not UTC | `services/inventory.py:24` |
| L8 | Free public hosting for the jury to test (rules §4.3 "if possible") | Docker image |

---

## Before you push at 11:50 (checklist)

- [ ] `python -m pytest -q` green
- [ ] `python -m pyflakes lacznik tests` clean
- [ ] `python -m lacznik reset && python -m lacznik serve` → log in as Tomasz → no raw keys on any page
- [ ] `python -m lacznik verify` → chain intact
- [ ] `git status` clean, `.env` not tracked, pushed to `master`
- [ ] GitHub web page shows the newest commit time before 12:00

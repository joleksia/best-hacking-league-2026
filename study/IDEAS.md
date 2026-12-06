# Ideas: simpler UI, simpler code, stronger story

What we saw (screenshots of every page, desktop 1440 px and phone 390 px, 6 Dec 01:20) and what to change.
Priority: **[H]** = before 12:00, small and safe. **[M]** = if time is left. **[L]** = after the hackathon.
Effort is a rough guess.

---

## 1. UI: from "admin console" to "what needs me now?"

### 1.1 Diagnosis (what makes it feel bad)

| Problem | Evidence | Effect on the jury |
|---|---|---|
| 12 navigation links + 6 header controls | `base.html:17–60`; at 1440 px the 12th link is cut off ("U…"); on a phone the nav scrolls sideways | "too complex to use under stress" — the opposite of the pitch |
| No single main action | dashboard has 7 equal widgets; the biggest coloured button is **Symuluj brak chmury** (a demo control) | the eye has nowhere to go |
| Raw machine text on the main screen | "Ostatnie wpisy": "Przebieg AI rules-082150a0 [rules]: Autopilot (decision models). Alerts: …" | looks unfinished, not like a product |
| Stale texts | login shows `role_admin`; assistant says "Router wybiera agentów"; dashboard "weryfikatory 0/2" | contradicts the pitch; looks vibe-coded |
| Forms take half the screen | Organizacja, Szkolenia, Dyżury show big "Nowy…" forms next to the lists | the page is about adding, not about seeing |
| The AI's best feature is hidden | the decision trace (`/ai/runs/<id>`) is under Ustawienia | the jury does not see "model czyta, kod decyduje" happening |

### 1.2 Principles for the redesign
1. **One question per screen.** Today = "what needs me now?". People = "who can work?". Supplies = "what runs out first?".
2. **One primary action per card.** Approve, Replace, Reserve. Everything else is a link.
3. **Status = colour + word + shape.** Never colour alone (also for colour-blind users and bright sunlight).
4. **Show the pipeline.** The assistant shows each stage lighting up while it works. This is the hook.
5. **Phone first for the supervisor.** Big touch targets (≥ 44 px), works at 380 px.

### 1.3 [H] Navigation: 5 + "Więcej" — 45 min
```
BEFORE  ● Łącznik  Pulpit Moje AsystentAI Mapa Projekty Ludzie Szkolenia Logistyka Organizacja Decyzje Dziennik U…  [Autopilot][●][PL][Tomasz▾][🔔][⏻]
AFTER   ● Łącznik   Dziś   Asystent   Decyzje (2)   Ludzie i dyżury   Zapasy   Więcej ▾          [● Lokalnie · Autopilot]  [🔔]  [TW ▾]
                                                                                 Więcej: Mapa · Projekty · Szkolenia · Organizacja · Dziennik
                                                                                 TW ▾:  język · zmień osobę (demo) · Ustawienia · Dziennik decyzji AI · Wyloguj
```
- One status pill instead of three controls: "● Chmura / Lokalnie / Reguły · Autopilot włączony". Click = a small
  panel with the two switches (cloud off, autopilot manual).
- Language + user switch + logout go into the avatar menu.
- Implementation: a `<details class="more">` dropdown needs no JavaScript. Keep every route.

### 1.4 [H] "Dziś" (dashboard) layout — 1.5 h
```
┌──────────────────────────────────────────────────────────────────────────┐
│ ✦ Napisz albo powiedz, co się dzieje…                         [🎤] [→]   │  ← command bar = hook
├──────────────────────────────────────────────────────────────────────────┤
│ CZEKA NA CIEBIE (2)                                                      │  ← only if something waits
│  #3 Zamiana: Anna Kowalska → Ołeh Kowalenko   79/100 · limit 24 h   [Zatwierdź] [Dlaczego?] │
├────────────────────────┬────────────────────────┬────────────────────────┤
│ LUDZIE        ▲ 2 ryzyka│ ZAPASY      ▲ woda 9.9 h│ MIEJSCA     118/150   │  ← 3 tiles, worst first
│ Anna 100% (czerwony)   │ Schron A: woda 9.9 h   │ Schron A 79% zajęte   │
│ Michał 78% (żółty)     │ agregat: paliwo 5.1 h  │ Schron B 58% zajęte   │
│ [Zobacz dyżury]        │ [Zarezerwuj]           │ [Mapa]                │
├────────────────────────┴────────────────────────┴────────────────────────┤
│ Ostatnio: 01:15 Autopilot zamienił Annę na Ołeha (✔ strażnik)  · 5 wpisów · [Dziennik] │
└──────────────────────────────────────────────────────────────────────────┘
```
- Move "Symuluj brak chmury" into the status pill panel (it stays one click away for the demo).
- KPI cards (164/230 people, 8 on duty, 5 tasks) become one thin line under the title.

### 1.5 [H] Assistant page: live pipeline strip — 1 h
The web API already streams events (`understand`, `plan`, `proposal`, `verify`, `verdicts`, `decision`, `done`;
see `pipeline.py` `emit(...)` and `static/js/assistant.js:30`). Show them as a strip above the answer:
```
 ● Rozumienie  →  ● Nazwy  →  ● Decyzja  →  ● Kontrola  →  ● Działanie
   GLM-5.2         Anna→#7     Ołeh 79/100   ✔ strażnik    ✔ #12 wykonano
                                             ✔ weryfikator
```
- Each dot turns from grey to filled when its event arrives; the label under it shows the one fact.
- Replace the right panel ("Jak to działa", stale) with "Ostatnia decyzja: dlaczego?" = the trace of the last run.
- This makes the whole pitch visible in one screen. Strongest single UI change for the 30 % creativity score.

### 1.6 [M] Visual polish — 1 h
- Tokens in `app.css:2–7` are fine; reduce to one accent (amber) + status colours. Remove amber from the big demo
  button.
- Headings: one size step bigger; card titles 15 px semibold; body 15 px.
- Tables: zebra off, row height 44 px, numbers right-aligned with `font-variant-numeric: tabular-nums`.
- Empty states with one action ("Nic nie czeka. Autopilot sprawdził 01:15.").
- Forms ("Nowy zespół", "Nowe szkolenie", "Nowy dyżur") behind a "+ Dodaj" button that opens the form.

### 1.7 [M] Phone (390 px)
- Bottom tab bar with 4 icons (Dziś, Asystent, Decyzje, Więcej) instead of the scrolling top nav.
- KPI cards 2 per row; action buttons into one "⋯" menu; the ✦ button must not cover the last row.

### 1.8 [L] Later
- Dark mode for night shifts; offline map tiles (PMTiles) for Warsaw; a kiosk "board" view for the shelter wall.

---

## 2. Code: easier to study, explain and change

### 2.1 [H] Make the core findable in 10 seconds — 20 min, no logic change
Add a short "MAP" block at the top of `README.md` (or keep `study/CORE_COMPONENTS.md`):
```
The 4 prompts:        ai/understand.py:28  ai/verify.py:24  ai/answer.py:29  ai/reporter.py:24
Models and fallbacks: ai/llm.py:44 (DEFAULT_CHAINS)   .env.example
Limits:               config.py:80–101
Decision table:       ai/proposals.py:37
Score + hard rules:   services/fatigue.py:305, :260
Hungarian:            ai/decide.py:57
Orchestrator:         ai/pipeline.py:112
Hash chain:           logbook.py:20
```

### 2.2 [M] Remove contradictions the jury can read — 30 min
- `decide.WEIGHTS` unused vs hardcoded weights in `fatigue.py:307–313` → one constant.
- Old words "agents", "router", "verifiers" (plural) in `rules.py`, `verify.py`, `pipeline.py`, `agents.py`.
- Hardcoded "/2" verifiers in `dashboard.html:27`.

### 2.3 [M] Rename files so the folder reads like the pipeline — 30 min, risky before the freeze
```
ai/understand.py  → ai/step1_understand.py      (or keep names; add the order in ai/__init__.py docstring)
ai/resolve.py     → ai/step2_resolve.py
ai/decide.py      → ai/step3_decide.py
ai/plan.py        → ai/step4_plan.py
ai/proposals.py   → ai/step5_check_and_act.py
```
Safer alternative before 12:00: write the order in `lacznik/ai/__init__.py` as a docstring. Renaming touches every
import and every test.

### 2.4 [L] Structural simplification
| Today | Proposal | Why |
|---|---|---|
| `web/app.py`: 1,071 lines, 99 routes | `web/routes/{dashboard,assistant,people,shifts,logistics,map,admin}.py` with `APIRouter` | one screen = one file |
| `i18n_ui.py`: 985 lines, 107 KB of 4-tuples | `i18n/pl.json`, `en.json`, `uk.json`, `ru.json` + a test that all keys exist | translators can work without Python |
| `tools.py` (971) + `tools_admin.py` (772) | `tools/read.py`, `tools/people.py`, `tools/shifts.py`, `tools/stock.py`, `tools/incidents.py` | find a tool by domain |
| `pipeline.run` complexity 53 | split into `understand_step`, `answer_step`, `act_step` functions | each stage testable on its own |
| `resolve.match` complexity 46 | split into `match_id`, `match_name`, `pick_best` | the "never trust a number" rule becomes one visible function |
| 11 docs, overlapping | `README` (run it) + `docs/HOW_IT_WORKS.md` (one diagram, the 7 steps, the 4 prompts, the fallbacks) + generated `AI_TOOLS.md` | one place to learn |

---

## 3. Story and demo ideas (cheap, high impact)

| Idea | Priority | Why it hooks |
|---|---|---|
| **Pull the plug on stage**: Wi-Fi off, pill turns from "Chmura" to "Lokalnie" to "Reguły", the system keeps working | [H] | the theme is resilience; this is the theme in 10 seconds |
| **Show one wrong reading being caught**: a message where the verifier says "reject" (e.g. ask to put a person with no first-aid skill on the medical shift by name) → blocked by the guard with the reason | [H] | proves "the model can misread, it cannot do harm" |
| **Tamper live**: `python -m lacznik tamper` → `verify` shows the broken entry id | [M] | the black box is concrete and memorable |
| **Voice in Ukrainian**: 🎤 a Ukrainian sentence, the plan comes back in Ukrainian | [M] | information chaos + inclusion, real for Poland in 2026 |
| **Greedy vs Hungarian slide**: 2 shifts, 1 interpreter; greedy fails, Hungarian fills both | [H] | one picture explains why code decides |
| **Phone on local Wi-Fi gets the notification** (QR on dashboard) | [M] | "one laptop is the server" made visible |

---

## 4. Product ideas for "next steps" (say them, do not build them)

| Idea | Value | Note |
|---|---|---|
| Radio / SMS input channels (FUTURE.md §1) | messages from the field without the app | Meshtastic or SMS gateway; deferred by the team |
| CP-SAT rosters for several days | fair, legal schedules for a week | `decide.py` interface is ready |
| Limited-duty factor per person | uses health/age without storing details | supervisor sets a number, not a diagnosis |
| Multi-site sync | several shelters, one picture | needs conflict-free replication; SQLite per site |
| Pilot with a gmina crisis team (Centrum Zarządzania Kryzysowego) | real feedback | the pitch's call to action |

---

## 5. First principles: why "model reads, code decides" is the right cut

- A decision about people's working time must be **repeatable** (same input → same choice), **rule-bound** (limits
  are law-like), **explainable** (a supervisor must defend it) and **available offline**.
- A language model is probabilistic, not repeatable, hard to bound, and needs a large machine or the cloud.
- Reading messy human language is exactly what a language model does best and rules do worst.
- So the boundary goes where the input stops being language: the model turns words into a structured form; from
  there, code (constraints → score → optimal assignment) is better on every one of the four properties.
- Where to be creative next: anything that is still language (radio transcripts, rumours vs official
  announcements, handover notes) can join the reading side; anything that is a choice under limits (rosters,
  routes, stock allocation) joins the decision side.

# Study guide: learn Łącznik well enough to defend it

Goal: in **90 minutes** every teammate can explain the system in 30 seconds, draw the pipeline from memory, point to
the 4 prompts, and answer the jury's hard questions. The rules allow AI coding tools, but we must "explain and defend
everything" (Regulamin §3.2b). This guide is how.

Priority: **[H]** = everyone. **[M]** = the person who answers technical questions. **[L]** = only if curious.

---

## 1. The 30-second explanation (memorise, everyone) [H]

> **PL:** Łącznik to asystent dla kierownika schronienia w kryzysie: ludzie, dyżury, zapasy. Model językowy tylko
> czyta wiadomość — po polsku, ukraińsku, głosem — i zamienia ją na formularz z nazwami. Decyzje, kto i ile,
> podejmuje kod: twarde limity, ocena, algorytm węgierski. Każdy krok sprawdza strażnik i drugi model z innej
> rodziny, a wszystko trafia do dziennika z łańcuchem hashy. Bez internetu działa na lokalnym modelu, a bez modelu —
> na regułach.
>
> **EN:** Łącznik helps a shelter manager in a crisis with people, shifts and supplies. A language model only reads
> the message — Polish, Ukrainian, voice — and turns it into a form with names. Code makes the decisions: hard limits,
> a score, the Hungarian algorithm. A code guard and a second model from another family check every step, and
> everything goes into a hash-chained log. Without Internet it runs on a local model; without a model, on rules.

---

## 2. The 90-minute path

| Min | What | How | Check yourself |
|---|---|---|---|
| 0–10 | Run it | `python -m lacznik reset && python -m lacznik serve`, log in as Tomasz Wójcik (PIN 1234). Click Dziś, Asystent, Decyzje, Ludzie, Logistyka, Mapa | You can say what each page is for |
| 10–20 | See one decision | Asystent: "Popraw dyżury". Open Decyzje → "Dlaczego?" → the trace | You can name the 7 stages in the trace |
| 20–35 | Read the orchestrator | `lacznik/ai/pipeline.py` lines 1–17 (docstring) and `run()` from line 112 | Draw the pipeline on paper without looking |
| 35–50 | Read prompt #1 | `lacznik/ai/understand.py:28–73` (the 10 rules) and `validate()` at `:93` | Say why the model never sees ids as choices |
| 50–60 | Read the decision table | `lacznik/ai/proposals.py:33–46` | Recite the 8 rows in order |
| 60–70 | Read the score and limits | `services/fatigue.py:1–13` (docstring), `:178` `_score`, `:305` `_score_candidate`; `config.py:80–101` | Write both formulas from memory |
| 70–80 | Read the fallbacks | `lacznik/ai/llm.py:1–11`, `:44`; `understand.py:195` (parser); `services/speech.py:1–20` | Name the 3 steps of each ladder |
| 80–90 | Drill | §5 questions, out loud, with a timer: 20 s per answer | ≥ 8 of 10 without notes |

Technical lead extra (+45 min) [M]: `resolve.py:204` (`match`), `decide.py:57–107` (Hungarian), `plan.py:98–160`,
`reporter.py` whole, `acp_agent.py:80–260`, `mcp_server.py`.

---

## 3. Mental model: 7 boxes, model only in the first and the last

```
              ┌───────────────────── language model ─────────────────────┐
message ─► 1 UNDERSTAND ──► 2 RESOLVE ──► 3 DECIDE ──► 4 PLAN ──► 5 CHECK ──► 6 ACT ──► 7 EXPLAIN
            (LLM: words      (code:        (code:        (code:     (guard +     (services,   (code writes
             → names)        names →       limits →      steps +    verifier +   SQLite,      reasons; LLM
                             records)      score →       refs)      decision     hash log)    phrases answers
                                           Hungarian)               table)                    to questions)
```
- The verifier in step 5 is also a model, but it only judges; it never creates.
- Step 1 has a no-model twin (the parser). Step 7 has a no-model twin (rules text).

---

## 4. The ten facts everyone must know (numbers) [H]

| # | Fact | Where it comes from |
|---|---|---|
| 1 | 1 model call to understand + 1 to verify (old design: up to ~15) | `pipeline.py`, `docs/PITCH.md` |
| 2 | 4 prompts in total | `understand.py:28`, `verify.py:24`, `answer.py:29`, `reporter.py:24` |
| 3 | 39 actions the model can fill; 58 tools (22 read, 36 write) | registry, measured |
| 4 | Score = 40 skill + 30 rest + 15 load + 10 language + 5 team | `fatigue.py:305` |
| 5 | Fatigue = worst of (h24/12, continuous/8, self-report); red ≥ 80 | `fatigue.py:178`, `config.py` |
| 6 | Limits: 12 h in 24 h, 8 h continuous, 8 h rest after 6 h block | `config.py:81–87` |
| 7 | Decision table: 8 rows, first match wins; high risk always waits | `proposals.py:37` |
| 8 | 87,806 official PSP refuge points offline (CC BY 4.0, data 2026-10-24) | `docs/DATASETS.md` |
| 9 | 82 automated tests (50 AI, 17 outputs, 15 core) | `tests/` |
| 10 | 4 languages: PL, EN, UK, RU in UI, answers and voice | `config.py:78` |

---

## 5. Question drill (the jury's likely questions, with short answers) [H]

Practise out loud. Answer in 20 seconds. Polish versions of the key ones are in `PITCH_TALKING_POINTS.md` §5.

### Architecture
1. **What does the language model actually do?** Two things: reads a message into a JSON form with names (one
   call), and phrases answers from facts code collected. It never chooses a person, a quantity or an id.
2. **Why not let the model decide? Models get smarter.** Working-time decisions must be repeatable, follow limits,
   be explainable and work offline. A model is none of these reliably. Code is all four.
3. **What if the model misreads the message?** Four nets: names must match real records (unclear → question); the
   verifier of another family checks "is this what was asked?"; the plan and the reason are shown; risky or doubtful
   steps wait for a human.
4. **Where is the tool calling?** The model fills an action form; code turns each action into a tool call with a
   guard. 58 tools. Any MCP client and JetBrains Air (ACP) call the same tools with the same checks.
5. **Is this a multi-agent system?** Yes, in the honest sense: a reader model, a verifier model of another family,
   deterministic decision models, and an autopilot loop, each with one job. We removed free-roaming tool agents on
   purpose because they invented ids in our logs.
6. **How do you stop invented ids?** The catalog has no id slots (`test_action_catalog_has_no_id_slots`). If a model
   writes a number anyway, it is accepted only when the record's name also matches (`test_a_made_up_id_is_never_used`).
7. **What is the Hungarian algorithm and why?** Optimal one-to-one assignment of people to places in O(n³).
   Greedy can give the only interpreter to the first shift and leave the second empty; Hungarian finds the best
   total. Pure Python, no Internet. (`test_hungarian_beats_greedy`)
8. **Why not OR-Tools?** For one-to-one assignment Hungarian is exact and has no dependency. Multi-day rosters with
   combined rules need CP-SAT; that is the next step, and `decide.py` returns the same `Choice` objects.
9. **What does the verifier see?** The request, the limits, each step with its code-written reason, and fresh facts
   from the database, not the planner's summary. Answers approve / reject / uncertain with a reason.
10. **Why a model from another family?** A model rates its own output higher (self-preference bias), and models of
    one family share blind spots. GLM reads, Qwen checks.

### Offline and hardware
11. **Your demo used the cloud. The task says local.** One OpenAI-compatible client: cloud → local is one `.env`
    line. The chain is GLM → local Qwen3 8B (Ollama) → rules. The task allows cloud for hardware reasons if the design
    runs locally; ours does, and we show it with Wi-Fi off. *(Only say "we show it" after H7 works.)*
12. **Is an 8B model enough?** Yes, because it does not run a tool loop. It fills one JSON form (~3,200-token
    prompt) using names it can copy. Answers to questions are phrased from facts code collected.
13. **What happens when there is no model at all?** The parser understands the common commands (swap, no-show,
    fix shifts, check supplies, new incident); its plans wait for a human. The autopilot never needed a model. Voice
    falls back to local whisper, then a saved voice note.
14. **How fast is it locally?** *(Measure in H7 and put the number here.)* Rule mode is instant.
15. **Phones without Internet?** The laptop is the server; phones join over local Wi-Fi (QR code on the dashboard).

### Safety, trust, privacy
16. **What is in the log?** Every change, as an entry whose hash includes the previous hash (SHA-256 chain). Edit any
    old entry and `verify` reports the first broken id. Each AI run's decision trace is sealed in the log too.
17. **Who can do what?** Two roles: Supervisor (full access) and Volunteer (own shifts/tasks). 20 "on behalf" tools
    only for a human supervisor. Physical facts (delivery done, check-out) and skill grants only by humans.
18. **Isn't autopilot dangerous?** It runs only what the decision table allows: guard must pass (checked again at
    execution), verifier must approve when reachable, high risk always waits, manual mode is one click.
19. **Privacy?** Health data (blood type, allergies) never goes into prompts or tool args (prompt rule 7 + code).
    Contacts are not repeated by the assistant. In local mode nothing leaves the laptop.
20. **Can the AI summary in the report lie?** Each sentence must cite log ids; code drops unknown ids and flags
    numbers not present in the cited entries; a second model checks the meaning; without a model, a deterministic
    cited summary.

### Data and process
21. **What dataset?** Official PSP refuge points (the data behind gdziesieukryc.pl), 87,806 points, CC BY 4.0,
    offline snapshot dated 2026-10-24; voivodeship outlines for the offline map; synthetic people and scenario.
22. **Did you build it during the hackathon?** Yes. Repo created at the start; the two commits at 11:58–11:59 hold
    only `.gitignore`, licence and a README stub. We used Claude Code as a coding assistant (allowed, §3.2b); the
    design decisions are ours, and the rebuild came from failures we found in our own logs.
23. **How do you know it works?** 82 automated tests with a scripted fake model (no network), including
    "never books one person twice", "plan steps depend on each other", "a made-up id is never used".
24. **What would you do with one more week?** CP-SAT rosters, radio/SMS input, limited-duty factor, split the web
    app by screen, pilot with a gmina crisis team.

---

## 6. Exercises (do at least two) [M]

1. **Change a limit and see the effect.** In `.env` set `LACZNIK_MAX_HOURS_24H=10`, restart, open Dyżury: more red.
2. **Break a name.** Ask "Zamień Anię na Ołeha" and "Zamień Annę Nowak na Ołeha": see `ok`, `ambiguous` or `not_found`
   in the trace's resolve step.
3. **See the guard win.** Ask to assign by name a person without first aid to the medical shift: the step is
   `blocked` with the reason.
4. **Kill the cloud.** Dashboard → Symuluj brak chmury; repeat a command; compare the trace (method `parser`, policy
   row `dr_parser_confirm`).
5. **Tamper.** `python -m lacznik tamper`, then `python -m lacznik verify`.
6. **Run one test and read it.** `python -m pytest -q tests/test_ai.py -k hungarian`.

---

## 7. Glossary (PL ↔ EN, one term per thing)

| PL | EN | Meaning here |
|---|---|---|
| rozumienie | understanding | step 1, the only reading by a model |
| rekord / dopasowanie nazw | record / name resolution | step 2 |
| model decyzyjny | decision model | code that chooses: limits → score → Hungarian |
| strażnik | guard | code check of hard rules on every write |
| weryfikator | verifier | second model, other family, approve/reject/uncertain |
| tabela decyzyjna | decision table | the 8-row autonomy policy |
| propozycja / plan | proposal / plan | a write waiting for checks or a human |
| autopilot | autopilot | the 5-minute loop, no language model |
| tryb reguł | rule mode | no model reachable: parser + rules |
| ślad decyzji | decision trace | the record of one run, sealed in the log |
| dziennik (czarna skrzynka) | log (black box) | hash-chained entries |
| punkty schronienia PSP | PSP refuge points | official shelter dataset |

---

## 8. First principles (why the design holds)

1. **Input is chaos, output must be law-abiding.** Crisis messages are messy (languages, voice, nicknames);
   staffing outcomes are bound by hours and skills. Use the tool that is good at each side.
2. **Every failure must degrade, not stop.** Cloud → local → rules for reading; verifier → guard-only for checking;
   cloud → whisper → voice note for speech. The worst case is "a human clicks Approve", never "nothing works".
3. **Trust needs evidence, not claims.** Reasons written by code, a trace per run, a hash chain per entry, tests per
   rule.
4. **Where change is possible:** more inputs on the reading side (radio, SMS, photos via a local VLM); better solvers
   on the deciding side (CP-SAT); more checks on the control side (a second local verifier of another family).

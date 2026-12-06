# START HERE — study pack for Łącznik (BHL 2026, AI)

Written 6 Dec 2026, ~01:30 CET, from the team's working copy (branch `dev-esyaman-ai-mvp`, uncommitted work
included), after running it: tests, every page in desktop and phone size, the ACP agent over stdio, and the demo
sentences in rule mode.

## Read in this order

| # | File | For whom | Time |
|---|---|---|---|
| 1 | [`TODO.md`](TODO.md) | everyone, first thing in the morning | 10 min |
| 2 | [`STUDY_GUIDE.md`](STUDY_GUIDE.md) | everyone (90-minute path + question drill) | 90 min |
| 3 | [`PITCH_TALKING_POINTS.md`](PITCH_TALKING_POINTS.md) | speakers; Polish script timed to 5:00 | 20 min |
| 4 | [`ARCHITECTURE_MAP.md`](ARCHITECTURE_MAP.md) | everyone once; then a lookup table | 15 min |
| 5 | [`CORE_COMPONENTS.md`](CORE_COMPONENTS.md) | technical answers: every prompt, config, tool, decision structure, fallback, with file:line | 20 min |
| 6 | [`IDEAS.md`](IDEAS.md) | UI person first; simplification and story ideas | 15 min |
| 7 | [`COMPLIANCE.md`](COMPLIANCE.md) | one person checks it before 11:45 | 5 min |
| — | `lacznik-explainer.html` | visual version: pipeline, fallbacks, decision table, file map, UI plan | 10 min |

## The five things that matter most right now

1. **Commit and push.** 55 changed + 20 new files exist only on one laptop. GitHub `master` does not have the new
   AI layer. (TODO H1, H2)
2. **The demo sentences in `docs/PITCH.md` break after the autopilot runs.** Anna is already swapped; Kacper has no
   shift. Use the tested sentences in TODO H6.
3. **Stale texts contradict the pitch:** login shows `role_admin`; the assistant page says "Router wybiera agentów";
   the dashboard says "weryfikatory 0/2". (TODO H3, H4, H5)
4. **Prove the local model and JetBrains Air on the real Mac.** Both are must-haves of the task; neither has been
   clicked through yet. Start Ollama with `OLLAMA_CONTEXT_LENGTH=8192`. (TODO H7, H8)
5. **Navigation: 12 links → 5 + "Więcej".** Biggest visible design gain for the least risk. (TODO H9, IDEAS §1)

## Facts measured, not copied

- Tests: 82 (`test_ai.py` 50, `test_outputs.py` 17, `test_core.py` 15); 81 pass; one fails only between 00:00
  and 01:06 UTC because of a seed date edge (TODO M7).
- Tools: 58 (22 read, 36 write; risk 4 low, 31 medium, 1 high); 39 actions in the model's form; 20 "on behalf".
- Understanding prompt: ~12,800 characters (~3,200 tokens) with the demo data.
- ACP: `initialize` → `session/new` → `session/prompt` work over stdio (rule mode).
- About 15,800 lines of Python, templates, JS and CSS.

## Should `study/` stay in the submitted repo?

It is written so the jury may read it. If the team prefers to keep the TODO and the pitch notes private, run before
the final push:
```bash
git rm -r --cached study && echo "study/" >> .gitignore && git commit -m "Keep study notes local"
```

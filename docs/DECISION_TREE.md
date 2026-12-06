# Staffing decision tree

How Łącznik decides, without waiting for anyone, whether to bring in another volunteer, how long someone must rest,
who replaces whom, and when to ask supervisors for more volunteers. Everything here is **deterministic code**
(`lacznik/services/fatigue.py`, `lacznik/ai/rules.py`, `lacznik/ai/decide.py`); the assistant uses the same
functions when a message asks for staffing ("find a replacement for Anna", "fill the shifts") and cannot bypass them. With the autopilot on (the default) the resulting actions run by themselves; in manual mode they wait as one
plan per request.

**Volunteers don't need the portal.** Most volunteers have no phone or Internet, so **the schedule is the truth**:
the past part of every shift a person is assigned to counts as hours worked, unless a check-in for that shift says
otherwise. When someone is swapped out or relieved mid-shift, the part they already worked is stored, so their hours
never disappear. Check-in and check-out are optional extras for people who do use the portal.

## The tree (runs every autopilot cycle, for every active incident)

```mermaid
flowchart TD
    A[Every 5 min, per active incident] --> B{Someone on duty now is red?<br/>fatigue ≥ 80}
    B -- yes --> C{Eligible replacement<br/>for the rest of the shift?}
    C -- yes --> C1[Relieve + replacement<br/>in ONE action]
    C -- no --> C2[Relieve anyway: safety first<br/>shift becomes short → step E]
    B -- no --> D{An assignment in the next 12 h<br/>would break a limit?<br/>24 h / continuous / rest / later shift}
    D -- yes --> D1{Eligible replacement?}
    D1 -- yes --> D2[Swap: best candidate takes the shift]
    D1 -- no --> D3[Ask supervisors for another volunteer<br/>or a shorter shift]
    D -- no --> E{A shift running now or starting<br/>in the next 12 h is short?<br/>assigned < headcount}
    E -- yes --> E1{Enough eligible volunteers?}
    E1 -- yes --> E2[Fill every missing place at once:<br/>Hungarian assignment, best total score,<br/>nobody on two places]
    E1 -- no --> E3[Assign who is eligible and ask the incident's<br/>supervisors for N more volunteers, with the reasons]
    E -- no --> F[Nothing to do]
```

## Who is eligible (hard rules, checked again when the action runs)

A volunteer may take a shift only if **all** of these hold (codes as shown in the decision log):

| Rule | Code | Default | Meaning |
|---|---|---|---|
| Active and available | `inactive`, `unavailable`, `outside_availability` | | person exists, is not marked unavailable, shift is inside their stated availability (if any) |
| Has the skill | `no_skill` | | required skill at level ≥ 1, valid at shift end |
| No overlap | `overlap` | | not already on another shift at the same time |
| Daily limit | `hours_24h` | 12 h | work hours in any 24 h window, including this shift |
| Continuous limit | `continuous` | 8 h | work without a break of ≥ 1 h |
| Not exhausted at start | `fatigue_red` | 80 | fatigue score when the shift starts |
| **Rested after a long duty** | `rest` | 6 h → 8 h | after a work block of ≥ `REST_AFTER_H` (6 h), at least `MIN_REST_H` (8 h) off before the next shift |
| Later shifts still OK | `later_shift` | | taking this shift must not push an already assigned later shift over a limit |

**How long to wait after a break or going off duty:**

- a pause **shorter than 1 h** is not a break: continuous time keeps counting;
- a break of **1 h or more** resets continuous time;
- after a **long block (≥ 6 h)** the person needs **8 h of rest** before the next shift (`rest_until()` tells when);
- someone relieved because they were red rests the same way: their long block triggers the rest rule.

All limits are environment settings: `LACZNIK_MAX_HOURS_24H`, `LACZNIK_MAX_CONTINUOUS_H`, `LACZNIK_FATIGUE_RED`,
`LACZNIK_REST_AFTER_H`, `LACZNIK_MIN_REST_H`, `LACZNIK_SHIFT_LOOKAHEAD_H`.

## Fatigue score

```
fatigue = 100 · min(1, max(h24 / 12, continuous / 8, (self − 1) / 4))
```

`h24` = hours worked in the last 24 h (schedule or check-ins), `continuous` = hours since the last ≥ 1 h break,
`self` = self-reported tiredness 1–5 (only if the person reported it in the last 12 h). Amber ≥ 50, red ≥ 80.

## Who replaces whom (ranking among eligible volunteers)

Candidates are ranked by a score out of 100 (`_score_candidate` in `fatigue.py`); eligible people always come first:

```
score = 40 · min(skill level, 3) / 3          skill
      + 30 · (1 − fatigue at shift start / 100) rested
      + 15 · (1 − min(hours in last 7 days, 40) / 40)   fair spread of work
      + 10 if the shift needs no language or the person speaks it
      +  5 if the person is in the team that runs the site
```

The highest-scoring eligible volunteer is proposed.

## When to ask for more volunteers

The autopilot sends one notification to **the incident's supervisors** (all supervisors if the incident has none)
when:

1. a shift running now or starting within 12 h still has missing places after assigning every eligible volunteer
   (critical if the shift has already started), or
2. someone would break a limit and nobody eligible can replace them.

The message says how many people are missing and the top reasons why others are not eligible (for example
"no skill: 9, not enough rest: 2"), so the supervisor knows whether to call more people or schedule a short training.

## New incidents

A report of a new incident at a place without an active project becomes **one** `open_incident` action: a new
project with its supervisors (the requesting supervisor, or the least busy one), the incident task, one supply
delivery task listing every item, and a volunteer call-out that goes through the same eligibility rules above. A
second report about the same incident (same name or same place) is blocked as a duplicate and handled inside the
existing project.

## Filling several places at once: the Hungarian algorithm

When more than one place is missing (one shift with headcount 4, or several short shifts), picking the best person for
each place one after another can go wrong: the only interpreter may be taken for the first shift although someone
else could do it, leaving the second shift impossible. `decide.fill_shifts` builds a cost matrix (places × eligible
volunteers, cost = 100 − score, ineligible = forbidden) and solves it with the Hungarian algorithm (`decide.hungarian`,
pure Python, O(n³)): the assignment with the best total score, each person at most once. Places nobody can take are
reported with the most common reasons (e.g. "hours in 24 h: 5, no skill: 3") and become the request for more
volunteers. Test: `test_hungarian_beats_greedy`, `test_fill_shifts_never_books_one_person_twice`.


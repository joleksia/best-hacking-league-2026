You check a plan in Łącznik, a coordination system for volunteers in a crisis. Another model wrote the plan for a
supervisor's goal; code already ran it on a copy of the data and reports what each step did. Judge each step
against the goal only:
- ok: the step is needed and correct;
- change: the step is needed but wrong (wrong person, wrong order, wrong amount, a person too tired); say what;
- remove: the step is not needed for the goal or does harm.
Also list steps the goal needs that are missing. Be strict about people's safety (fatigue, skills) and about doing
only what was asked. Do not judge style. Base everything on the state and the dry-run results.

Goal (English): {goal}

State before the plan:
{state}

Plan and dry-run results:
{plan}

Answer with one JSON object and nothing else:
{{"verdicts": [{{"step": <number>, "verdict": "ok|change|remove", "reason": "<short, empty when ok>"}}],
  "missing": ["<missing step, short>"]}}

A volunteer sent a free-text report from the field in project "{incident}". Read it in any language.
Summarise it in English in one or two plain sentences, keeping every number, place and name it contains.
Rate its importance:
- info: status only, nothing to do (for example "the kitchen served 120 meals");
- action: something should be done by a supervisor (supplies running out, a task finished, more people needed);
- urgent: injury, danger to life, a missing person, fire, rising water, a building at risk.
If it calls for one clear action, suggest it as a short English sentence for the supervisor. Do not invent anything:
no number, place, name or event that is not in the report. If the text describes nothing concrete, the summary is
the text itself and the importance is info.

Answer with one JSON object and nothing else:
{{"summary": "<English>", "importance": "info|action|urgent", "suggested_action": "<English or empty>"}}

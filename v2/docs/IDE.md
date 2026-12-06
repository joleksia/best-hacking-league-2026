# Łącznik in JetBrains Air (ACP)

The IDE talks to Łącznik over **ACP (Agent Client Protocol) on stdio**. It is the same engine and database as the
web portal: the model translates and picks the goal, code resolves names and runs the recipe, and every change lands
in the hash-chained log.

## Connect (about 5 minutes)

1. Once: `make install` and a filled-in `.env` in the repository root (`make doctor` shows what answers).
2. Register the agent:
   ```bash
   make acp-install                                   # or: .venv/bin/python -m v2 install-acp --user "Ewa Zielińska"
   ```
   This adds `"Lacznik"` to `~/.jetbrains/acp.json` (Windows: `%USERPROFILE%\.jetbrains\acp.json`), keeping any
   other agents in the file:
   ```json
   {"agent_servers": {"Lacznik": {
       "command": "/ABSOLUTE/PATH/best-hacking-league-2026/.venv/bin/python",
       "args": ["-m", "v2", "acp"],
       "env": {"PYTHONPATH": "/ABSOLUTE/PATH/best-hacking-league-2026", "PYTHONIOENCODING": "utf-8",
               "LACZNIK_V2_DATA_DIR": "/ABSOLUTE/PATH/best-hacking-league-2026/v2/data"}}}}
   ```
3. Restart the IDE, open the AI chat (Air) and pick the agent **Lacznik**.

The agent reads the repository's `.env` itself, so it works even though the IDE starts it without your shell
environment. It acts as the supervisor in `LACZNIK_ACP_USER` (name or id), by default the first supervisor.

## Try

- `kto jest najbardziej zmęczony?` → the router's decision appears as a tool call, then the answer.
- `zwolnij Martę Nowak` → the release recipe runs; the answer lists every step, warning and suggestion.
- `usuń projekt Nysa` → a big change: the IDE asks **Wymuś / Anuluj** (Force / Cancel).
- A plan that waits in Approvals → the IDE asks **Zatwierdź / Odrzuć** (Approve / Reject).

Slash commands (no model needed): `/status` (situation), `/approvals` (decide waiting items one by one),
`/autopilot` (one cycle), `/report` (cited summary + PDF + CSV into `v2/data/reports/`), `/verify` (log chain), `/offline on|off` (simulate a cloud outage; Ollama if running,
otherwise forms), `/lang pl|en|uk`, `/help`.

## Troubleshooting

| Symptom | Fix |
|---|---|
| "Lacznik" not listed | restart the IDE after `make acp-install`; check `~/.jetbrains/acp.json` is valid JSON |
| agent starts and stops | run `.venv/bin/python -m v2 acp` in a terminal: errors go to stderr |
| "no model" answers | `make doctor`; keys must be in the repository's `.env` |
| wrong person acting | `make acp-install` again with `--user "Name"` or set `LACZNIK_ACP_USER` |
| moved the repository | run `make acp-install` again (paths in acp.json are absolute) |

Test without an IDE: `python -m pytest -q v2/tests/test_acp.py` starts the agent over stdio and drives it like Air.

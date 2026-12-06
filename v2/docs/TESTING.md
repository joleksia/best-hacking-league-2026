# Testing — Łącznik v2

Where it goes: `v2/docs/TESTING.md`.

```bash
make test              # = .venv/bin/python -m pytest -q
```

The suite needs **no network and no model**. `tests/conftest.py` provides stand-ins: a fake model, a fake
whisper.cpp server and a fake ACP client. It runs the same on a laptop with Wi-Fi off.

## What is covered (174 tests in 15 files on master)

| File | Tests | What it checks |
|---|---|---|
| `test_ai.py` | 38 | router routes, planner → dry run → verifier → revise, model failover |
| `test_tools.py` | 23 | each atomic tool's preconditions and log entries |
| `test_web.py` | 23 | portal pages in Polish, English and Ukrainian; the `POST /do/<tool>` write handler |
| `test_recipes.py` | 20 | recipe step order, big-change warnings, replacement search |
| `test_autopilot.py` | 19 | fatigue thresholds, rotation, hand-overs, autonomy modes |
| `test_config.py` | 9 | `.env` loading and defaults |
| `test_settings_tree.py` | 8 | editable tree variables, ranges, presets |
| `test_schema_seed.py` | 6 | schema and demo seed |
| `test_reports.py` | 6 | PDF/CSV report, citation filtering |
| `test_offline.py` | 5 | behaviour with every cloud model unavailable |
| `test_shelters.py` | 4 | PSP shelter dataset loading |
| `test_showcase.py` | 4 | the demo showcase incidents |
| `test_speech.py` | 4 | speech failover to whisper.cpp and voice note |
| `test_mcp.py` | 3 | MCP tools, names instead of ids, `force` |
| `test_acp.py` | 2 | ACP agent over stdio |

Counts are `def test_` per file; parametrised tests run more cases.

## Manual checks before a demo

```bash
make doctor     # which models and speech engines answer
make reset      # fresh demo (flood in Nysa, 15 people) relative to now
make verify     # hash chain intact
```

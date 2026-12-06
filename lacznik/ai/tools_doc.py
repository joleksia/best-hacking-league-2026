"""Generate docs/AI_TOOLS.md from the tool registry, so the documentation always matches the code.

    python -m lacznik tools-doc        # rewrites docs/AI_TOOLS.md
A test fails when the file is out of date.
"""
from __future__ import annotations

from pathlib import Path

from .. import config
from .intents import MACROS, catalog
from .tools import REGISTRY

DOC_PATH = config.REPO_DIR / "docs" / "AI_TOOLS.md"

HEADER = """# What the assistant can do: actions, read tools, write tools

*Generated from the code by `python -m lacznik tools-doc` — do not edit by hand.*

The language model never calls these tools and never sees an id. It reads the message and fills in **actions**
with names (the first table): `person`, `shift`, `skill`, `location`… Code then resolves the names, lets the
**decision models** fill the slots marked `*` (the best eligible person, the person's shift, the warehouse and the
quantity), writes the reason, and turns each action into a **proposal** of the write tool with the same name.
Nothing changes until a proposal passes the code guard, the verifier model and the autonomy policy
(see [ARCHITECTURE.md](ARCHITECTURE.md) and [AI_MODES.md](AI_MODES.md)). Questions are answered from the **read
tools**, run by code for the topics the model names.

* **Risk** decides what the autopilot may run by itself: low and medium yes, high always waits for a supervisor.
* **On behalf** tools record a fact or decision only a person can give (a new person joins, a delivery arrived,
  someone passed a training or went home, an incident is over). They are allowed only when a **supervisor asks in
  the chat or the IDE**, never from the autopilot, and they run in that supervisor's name.
* Health data (blood type, allergies) is never accepted by any tool; tools never show contact or health data.

"""


def _params(tl) -> str:
    out = []
    for name, spec in tl.params.items():
        if name == "reason":
            continue
        req = "**" if name in tl.required else ""
        kind = spec.get("type", "")
        if spec.get("enum"):
            kind = " \\| ".join(spec["enum"])
        out.append(f"{req}{name}{req} ({kind})")
    return ", ".join(out) or "—"


def render() -> str:
    from ..services.people import SYSTEM_ACTOR
    cat = catalog({**SYSTEM_ACTOR, "role": "supervisor"})
    lines = [HEADER, f"## Actions the model fills in ({len(cat)})\n",
             "`slot?` optional · `slot*` chosen by a decision model when the message does not name it · "
             "entity slots take names, resolved by code.\n", "| Action | Slots | Meaning |", "|---|---|---|"]
    for a in cat.values():
        kind = " (macro)" if a.name in MACROS else ""
        lines.append(f"| `{a.name}`{kind} | {', '.join(s.render() for s in a.slots) or '—'} | "
                     f"{a.description.replace('|', '/')} |")
    reads = sorted((t for t in REGISTRY.values() if t.kind == "read"), key=lambda t: t.name)
    writes = sorted((t for t in REGISTRY.values() if t.kind == "write"), key=lambda t: t.name)
    lines += ["", f"## Read tools ({len(reads)})\n", "| Tool | Used by | Returns | Parameters |", "|---|---|---|---|"]
    for tl in reads:
        lines.append(f"| `{tl.name}` | {', '.join(tl.domains)} | {tl.description.replace('|', '/')} | {_params(tl)} |")
    lines += ["", f"## Write tools ({len(writes)}) — every call becomes a proposal\n",
              "| Tool | Used by | Risk | On behalf | Who may ask | What it proposes | Parameters (**required**) |",
              "|---|---|---|---|---|---|---|"]
    for tl in writes:
        lines.append(f"| `{tl.name}` | {', '.join(tl.domains)} | {tl.risk} | {'yes' if tl.on_behalf else ''} | "
                     f"{'supervisor in chat/IDE' if tl.on_behalf else tl.min_role} | "
                     f"{tl.description.replace('PROPOSE ', '').replace('|', '/')} | {_params(tl)} |")
    lines += ["", "Every write tool also takes a required `reason`: written by code from the decision (who was chosen "
                  "and why), shown in the decision log (Settings → AI decision log).", ""]
    return "\n".join(lines)


def write(path: Path | None = None) -> Path:
    path = path or DOC_PATH
    path.write_text(render(), encoding="utf-8")
    return path

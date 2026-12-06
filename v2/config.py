"""Settings from .env files, loaded by every entry point (web, CLI, MCP, ACP) before anything reads os.environ.

v1 loaded .env itself; v2 used to read only the shell's environment, so `python -m v2.web` started without API keys
and the assistant answered "no model". Now:

- files, in order: the repository's `.env`, then `v2/.env` (LACZNIK_ENV_FILE=<path> adds one more, `none` skips all);
- a variable already set in the real environment always wins (Docker, CI, an IDE's env block);
- `KEY=value  # comment`, quotes and `export KEY=value` are understood;
- v1 names that mean the same thing are translated (STT_LOCAL=whispercpp:<url> -> STT_WHISPERCPP_URL).

The tests never call load_env(), so they never see real keys.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import MutableMapping

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
ENV_FILES = (ROOT / ".env", HERE / ".env")

# v1 settings that v2 does not read (its limits live in Settings -> Decision tree); listed by `python -m v2 doctor`
V1_ONLY = ("LLM_REPORTER", "LLM_VERIFIER_2", "LACZNIK_AUTOPILOT", "LACZNIK_AUTOPILOT_INTERVAL", "LACZNIK_MAX_HOURS_24H",
           "LACZNIK_MAX_CONTINUOUS_H", "LACZNIK_FATIGUE_AMBER", "LACZNIK_FATIGUE_RED", "LACZNIK_STOCK_CRITICAL_H",
           "LACZNIK_STOCK_LOW_H", "LACZNIK_EXPIRY_WARN_DAYS", "LACZNIK_GENERATOR_LOW_H", "LACZNIK_MAX_AGENT_STEPS",
           "LACZNIK_LANG", "LACZNIK_PORT", "LACZNIK_DEMO", "LACZNIK_DB", "LACZNIK_ACP_LANG")

_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")

loaded: list[str] = []           # files read by the last load_env(), shown by doctor


def parse_env(text: str) -> dict[str, str]:
    """KEY=value lines -> dict. Unquoted values end at ' #'; quoted values keep everything inside the quotes."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        m = _LINE.match(line)
        if not m:
            continue
        key, val = m.group(1), m.group(2).strip()
        if val[:1] in ("'", '"'):
            q = val[0]
            end = val.find(q, 1)
            val = val[1:end] if end > 0 else val[1:]
        else:
            val = re.split(r"\s+#", val, maxsplit=1)[0].strip()
        out[key] = val
    return out


def _files() -> list[Path]:
    extra = os.environ.get("LACZNIK_ENV_FILE", "").strip()
    if extra.lower() in ("none", "off", "0"):
        return []
    return [*ENV_FILES, *([Path(extra).expanduser()] if extra else [])]


def compat(environ: MutableMapping[str, str]) -> None:
    """v1 names with the same meaning: only fills a v2 name that is still unset."""
    stt = environ.get("STT_LOCAL", "").strip()
    if stt.lower().startswith("whispercpp:") and not environ.get("STT_WHISPERCPP_URL"):
        environ["STT_WHISPERCPP_URL"] = stt.split(":", 1)[1].strip()


def load_env(files: list[Path] | None = None, environ: MutableMapping[str, str] | None = None) -> list[str]:
    """Read the .env files into the environment without overriding variables that are already set."""
    environ = os.environ if environ is None else environ
    preset = set(environ)
    loaded.clear()
    for path in (_files() if files is None else files):
        if not path.is_file():
            continue
        for key, val in parse_env(path.read_text(encoding="utf-8", errors="replace")).items():
            if key not in preset:          # later files override earlier files, never the real environment
                environ[key] = val
        loaded.append(str(path))
    compat(environ)
    return list(loaded)


def v1_only_set(environ: MutableMapping[str, str] | None = None) -> list[str]:
    environ = os.environ if environ is None else environ
    return [k for k in V1_ONLY if environ.get(k)] + (["STT_LOCAL"] if environ.get("STT_LOCAL") and
                                                     not environ.get("STT_LOCAL", "").lower().startswith("whispercpp:")
                                                     else [])

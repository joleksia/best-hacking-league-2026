"""Configuration: paths, .env loading and tunable limits.

Everything is read from environment variables, optionally loaded from a `.env`
file in the repository root. The ACP agent is started by the IDE without your
shell environment, so the `.env` file is the reliable place for API keys.
"""
from __future__ import annotations

import os
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_DIR = PACKAGE_DIR.parent
ASSETS_DIR = PACKAGE_DIR / "assets"
DATA_DIR = Path(os.environ.get("LACZNIK_DATA_DIR", REPO_DIR / "data"))


def parse_dotenv(path: Path) -> list[tuple[str, str]]:
    """KEY=VALUE lines of a .env file, in order. Quotes are optional; ' #' starts a trailing comment."""
    out = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        else:
            # strip trailing inline comment: VALUE  # comment
            hash_pos = value.find(" #")
            if hash_pos != -1:
                value = value[:hash_pos].rstrip()
            elif value.startswith("#"):
                value = ""
        out.append((key, value))
    return out


def load_dotenv(path: Path | None = None) -> None:
    """Minimal .env loader. Existing env vars win; for a key listed twice the first line wins."""
    path = path or (REPO_DIR / ".env")
    if not path.exists():
        return
    for key, value in parse_dotenv(path):
        os.environ.setdefault(key, value)


load_dotenv()


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


DB_PATH = Path(env("LACZNIK_DB", str(DATA_DIR / "lacznik.db")))
SHELTER_SNAPSHOT = DATA_DIR / "shelters" / "psp_snapshot.csv.gz"
SHELTER_CSV_URL = "https://gdziesieukryc.pl/PS_XML/punkty_schronienia.csv"
BACKUP_DIR = DATA_DIR / "backups"

TIMEZONE = env("LACZNIK_TZ", "Europe/Warsaw")
DEFAULT_LANG = env("LACZNIK_LANG", "pl")
LANGS = ("pl", "en", "uk", "ru")

# --- Fatigue and shift limits (defaults are tunable heuristics, see docs/ARCHITECTURE.md)
MAX_HOURS_24H = env_float("LACZNIK_MAX_HOURS_24H", 12.0)      # work hours in any 24 h window
MAX_CONTINUOUS_H = env_float("LACZNIK_MAX_CONTINUOUS_H", 8.0)  # hours without a 1 h+ break
FATIGUE_AMBER = env_int("LACZNIK_FATIGUE_AMBER", 50)
FATIGUE_RED = env_int("LACZNIK_FATIGUE_RED", 80)
BREAK_GAP_H = 1.0  # a gap shorter than this does not reset continuous work
REST_AFTER_H = env_float("LACZNIK_REST_AFTER_H", 6.0)   # a work block this long requires a long rest afterwards
MIN_REST_H = env_float("LACZNIK_MIN_REST_H", 8.0)       # length of that rest before the next shift
SHIFT_LOOKAHEAD_H = env_float("LACZNIK_SHIFT_LOOKAHEAD_H", 12.0)  # autopilot fills shifts starting this soon

# --- Stock forecast thresholds (hours of supply left)
STOCK_CRITICAL_H = env_float("LACZNIK_STOCK_CRITICAL_H", 12.0)
STOCK_LOW_H = env_float("LACZNIK_STOCK_LOW_H", 24.0)
EXPIRY_WARN_DAYS = env_int("LACZNIK_EXPIRY_WARN_DAYS", 7)
GENERATOR_LOW_H = env_float("LACZNIK_GENERATOR_LOW_H", 6.0)

# --- AI
AUTOPILOT_INTERVAL_S = env_int("LACZNIK_AUTOPILOT_INTERVAL", 300)
AUTOPILOT_ENABLED = env("LACZNIK_AUTOPILOT", "1") == "1"
LLM_TIMEOUT_S = env_float("LACZNIK_LLM_TIMEOUT", 60.0)
LOCAL_LLM_TIMEOUT_S = env_float("LACZNIK_LOCAL_LLM_TIMEOUT", 180.0)  # an 8B model on a laptop CPU is slow
MAX_PROPOSALS_PER_RUN = env_int("LACZNIK_MAX_PROPOSALS", 20)  # steps one chat/IDE/MCP request may plan

# --- Web
HOST = env("LACZNIK_HOST", "0.0.0.0")
PORT = env_int("LACZNIK_PORT", 8000)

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


def load_dotenv(path: Path | None = None) -> None:
    """Minimal .env loader (KEY=VALUE lines). Existing env vars win."""
    path = path or (REPO_DIR / ".env")
    if not path.exists():
        return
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

# --- Stock forecast thresholds (hours of supply left)
STOCK_CRITICAL_H = env_float("LACZNIK_STOCK_CRITICAL_H", 12.0)
STOCK_LOW_H = env_float("LACZNIK_STOCK_LOW_H", 24.0)
EXPIRY_WARN_DAYS = env_int("LACZNIK_EXPIRY_WARN_DAYS", 7)
GENERATOR_LOW_H = env_float("LACZNIK_GENERATOR_LOW_H", 6.0)

# --- AI
AUTOPILOT_INTERVAL_S = env_int("LACZNIK_AUTOPILOT_INTERVAL", 300)
AUTOPILOT_ENABLED = env("LACZNIK_AUTOPILOT", "1") == "1"
LLM_TIMEOUT_S = env_float("LACZNIK_LLM_TIMEOUT", 60.0)
MAX_AGENT_STEPS = env_int("LACZNIK_MAX_AGENT_STEPS", 6)
MAX_PROPOSALS_PER_RUN = env_int("LACZNIK_MAX_PROPOSALS", 6)   # per chat/IDE request; autopilot gets 3x

# --- Web
HOST = env("LACZNIK_HOST", "0.0.0.0")
PORT = env_int("LACZNIK_PORT", 8000)

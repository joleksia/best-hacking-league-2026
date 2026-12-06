"""Old import path. The assistant is now one pipeline (pipeline.py): the model reads, code decides."""
from __future__ import annotations

from .pipeline import brief, history, outcome_lines, run

_brief = brief
_outcome_lines = outcome_lines
__all__ = ["run", "history", "outcome_lines", "brief"]

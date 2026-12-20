"""Optional in-memory aggregate scoped to one run. Never attach to an output."""
from collections import Counter
from threading import Lock

from app.agents.agent2.dlp_errors import MESSAGES

_PHASE = {"submit_search_plan": "PLAN", "choose_next_action": "TOOL",
          "choose_next_actions": "TOOL", "submit_judgment": "JUDGMENT"}
_ORIGINS = {"REQUEST", "BASELINE", "ITEM", "SECTION", "HISTORY", "OTHER"}
_SHAPES = {"TEXT", "OTHER", "SECTION_TEXT", "SECTION_HEADING", "SECTION_QUOTE",
           "SECTION_SNIPPET", "CLIPPED_SNIPPET", "COMPARISON"}
_FAMILIES = {"JOIN_OVERLAP", "GUIDE_OVERLAP", "COST_MARGIN", "LABOR_PAY",
             "DOCUMENT", "PAYMENT", "CONFIDENTIAL", "MULTIPLE", "UNKNOWN",
             "COMPACT_MATCH", "CELL_JOIN", "HIDDEN_VALUE"}


class HoldCounts:
    def __init__(self):
        self._lock = Lock()
        self._counts = Counter()

    def record(self, tool, code, origin, hint):
        shape, family = hint or ("OTHER", "UNKNOWN")
        if not all(type(x) is str for x in (tool, code, origin, shape, family)):
            return
        if code not in MESSAGES or origin not in _ORIGINS or shape not in _SHAPES or family not in _FAMILIES:
            return
        key = ("A2_DIAG_1", _PHASE.get(tool, "OTHER"), origin, shape, family, "HOLD", code)
        with self._lock:
            self._counts[key] += 1

    def snapshot(self):
        with self._lock:
            return dict(self._counts)


class Prompt(str):
    """Line provenance assigned by server builders. Never infer it from prompt syntax."""
    def __new__(cls, lines, sources):
        result = super().__new__(cls, "\n".join(lines))
        labels = []
        for i, part in enumerate(lines):
            if isinstance(part, cls):
                labels.extend(part.origins)
            else:
                labels.extend([sources.get(i, "OTHER")] * (part.count("\n") + 1))
        result.origins = tuple(labels)
        return result

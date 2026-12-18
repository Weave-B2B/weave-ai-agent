"""Execution-local replacement evidence. Never persist a model prompt or original text."""
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
from threading import Lock

_current = ContextVar("masking_report", default=None)


def digest(text):
    return sha256(text.encode()).hexdigest()


class Report:
    def __init__(self, enabled):
        self.enabled = enabled
        self.fields = {}
        self.lock = Lock()
        self.extra = Counter()
        self.held = False
        self.queries = set()

    def summary(self):
        if not self.enabled:
            return {"status": "OFF"}
        if self.held:
            return {"status": "HELD"}
        query = {"queryStatus": "MASKED" if "MASKED" in self.queries else "CLEAR"} if self.queries else {}
        if not self.fields and not self.extra and not query:
            return None
        counts = self.extra.copy()
        examples = []
        for key, marks in sorted(self.fields.items()):
            counts.update(m[2] for m in marks)
            if marks and len(examples) < 12 and len(marks) <= 80:
                examples.append({"digest": key, "marks": marks})
        return {**query, "status": "MASKED" if counts else "CLEAR", "counts": dict(counts), "examples": examples}


@contextmanager
def capture(enabled=True):
    report = Report(enabled)
    token = _current.set(report)
    try:
        yield report
    finally:
        _current.reset(token)


def note(text, end, merged):
    report = _current.get()
    if report is None or not text:
        return
    marks = [[a, b, "AMOUNT" if kind.startswith("AMOUNT_") else
              "UNIT_PRICE" if kind.startswith("UNIT_PRICE_") else kind] for a, b, kind in merged]
    if end < len(text):
        marks.append([end, len(text), "OMITTED"])
    with report.lock:
        report.fields[digest(text)] = marks


def query_status(status):
    report = _current.get()
    if report is not None:
        with report.lock:
            report.queries.add(status)


def hidden(kind):
    report = _current.get()
    if report is not None:
        with report.lock:
            report.extra[kind] += 1


def hold():
    report = _current.get()
    if report is not None:
        report.held = True

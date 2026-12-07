"""Core of the retrieval acceptance harness (project-hub#155).

Given a search callable ``search(query, project_id) -> list[dict]`` (the real
``tools.search.search_notes``, current or baseline), a list of questions and a top-N cut,
it measures how often the expected source is among the top N hits — the retrieval metric the
epic promised to report instead of assert. It knows nothing about how the fixture is built or
how the baseline is reached; those live in ``acc_fixture`` and ``acc_baseline``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from acc_questions import Question

SearchFn = Callable[..., list[dict]]
TextOf = Callable[[dict], str]


@dataclass
class QuestionOutcome:
    question: Question
    source_hit: bool
    rank: Optional[int]  # 1-based position of the matching hit, None on a miss
    phrase_hit: Optional[bool]  # None when the question defines no expected_phrase
    found_sources: list[str]  # the sources of the top-N hits, for miss diagnostics

    def describe(self) -> str:
        if not self.source_hit:
            seen = ", ".join(self.found_sources) or "nothing"
            return f"MISS  {self.question.query!r} → expected {self.question.expected_source!r}, top hits: {seen}"
        phrase = "" if self.phrase_hit is None else (" phrase✓" if self.phrase_hit else " phrase✗")
        return f"hit   {self.question.query!r} → {self.question.expected_source!r} @#{self.rank}{phrase}"


@dataclass
class MeasureResult:
    outcomes: list[QuestionOutcome] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.outcomes)

    @property
    def hits(self) -> int:
        return sum(1 for o in self.outcomes if o.source_hit)

    @property
    def phrase_hits(self) -> int:
        return sum(1 for o in self.outcomes if o.phrase_hit)


def _source_name(result: dict) -> str:
    if result.get("source_type") == "attachment":
        return result.get("attachment_name") or ""
    return result.get("title") or ""


def _matches(result: dict, expected_source: str) -> bool:
    return expected_source.strip().lower() in _source_name(result).lower()


def attachment_text(result: dict) -> str:
    """The full extracted text of an attachment hit, or ``""`` for a note hit.

    An attachment hit carries its owning note's ``title``/``content`` and only a short
    ``snippet`` of the attachment around the query, so a phrase further away in the
    attachment would look absent. This reads the stored text file instead, through the
    note's attachment entries (``text_path``).
    """
    if result.get("source_type") != "attachment":
        return ""
    from tools.attachments import list_attachments

    name = result.get("attachment_name")
    for entry in list_attachments(result["id"]):
        if entry.get("name") == name and entry.get("text_path"):
            try:
                return Path(entry["text_path"]).read_text(encoding="utf-8", errors="replace")
            except OSError:
                return ""
    return ""


def _phrase_present(result: dict, phrase: str, text_of: Optional[TextOf]) -> bool:
    parts = [str(result.get(key, "") or "") for key in ("snippet", "title", "content")]
    if text_of is not None:
        parts.append(text_of(result))
    return phrase.lower() in " ".join(parts).lower()


def evaluate(
    results: list[dict], question: Question, top_n: int, text_of: Optional[TextOf] = None
) -> QuestionOutcome:
    """Judge one question's search results.

    ``text_of`` returns a hit's full source text for the phrase check (see
    :func:`attachment_text`); without it the phrase is looked for in the snippet, title and
    content only.
    """
    top = results[:top_n]
    rank: Optional[int] = None
    matched: Optional[dict] = None
    for position, result in enumerate(top, start=1):
        if _matches(result, question.expected_source):
            rank = position
            matched = result
            break

    if question.expected_phrase:
        phrase_hit: Optional[bool] = matched is not None and _phrase_present(
            matched, question.expected_phrase, text_of
        )
    else:
        phrase_hit = None

    return QuestionOutcome(
        question=question,
        source_hit=matched is not None,
        rank=rank,
        phrase_hit=phrase_hit,
        found_sources=[_source_name(r) or "(unnamed)" for r in top],
    )


def measure(
    search: SearchFn,
    questions: list[Question],
    project_id: int,
    top_n: int,
    text_of: Optional[TextOf] = None,
) -> MeasureResult:
    outcomes = [evaluate(search(q.query, project_id), q, top_n, text_of) for q in questions]
    return MeasureResult(outcomes=outcomes)


def _reset_caches() -> None:
    """Drop the per-process config and FTS-capability caches so a redirected HOME takes
    effect even if ``tools`` was already imported under a different HOME."""
    import tools.config as config
    import tools.search_index as search_index

    config._config_cache = None
    search_index._capable = None


def use_home(monkeypatch, home) -> None:
    """Redirect HOME/USERPROFILE to ``home`` for the duration of a test and reset caches.

    The fixture database, docs folder and all search then live under ``home`` instead of the
    real ``~/.project-hub``, so the harness never touches a user's data.
    """
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    _reset_caches()


def use_home_env(home) -> None:
    """Like :func:`use_home` but for the CLI (no pytest monkeypatch): mutates the process
    environment directly. The CLI runs in its own short-lived process, so this is safe."""
    import os

    os.environ["HOME"] = str(home)
    os.environ["USERPROFILE"] = str(home)
    _reset_caches()


def _rate(hits: int, total: int) -> str:
    pct = (hits / total * 100) if total else 0.0
    return f"{hits}/{total} ({pct:.0f}%)"


def format_report(
    current: MeasureResult,
    baseline: Optional[MeasureResult],
    coverage_line: str,
    top_n: int,
) -> str:
    """A plain-text side-by-side report: per-question baseline vs. current, then hit rates
    and the #154 coverage line. ``baseline`` is ``None`` when no baseline checkout was given."""
    lines: list[str] = []
    lines.append(f"Retrieval acceptance (top-N = {top_n})")
    lines.append("=" * 72)

    width = max((len(o.question.question) for o in current.outcomes), default=8)
    width = min(width, 56)
    header = f"{'Question'.ljust(width)}  {'baseline':>8}  {'current':>8}"
    lines.append(header)
    lines.append("-" * len(header))

    for index, cur in enumerate(current.outcomes):
        label = cur.question.question
        label = (label[: width - 1] + "…") if len(label) > width else label.ljust(width)
        cur_cell = f"#{cur.rank}" if cur.source_hit else "miss"
        if baseline is not None and index < len(baseline.outcomes):
            base = baseline.outcomes[index]
            base_cell = f"#{base.rank}" if base.source_hit else "miss"
        else:
            base_cell = "n/a"
        lines.append(f"{label}  {base_cell:>8}  {cur_cell:>8}")

    lines.append("-" * len(header))
    base_rate = _rate(baseline.hits, baseline.total) if baseline is not None else "n/a"
    cur_rate = _rate(current.hits, current.total)
    lines.append(f"{'Hit rate (source in top N)'.ljust(width)}  {base_rate:>8}  {cur_rate:>8}")

    phrase_defined = sum(1 for o in current.outcomes if o.phrase_hit is not None)
    if phrase_defined:
        phrase_rate = _rate(current.phrase_hits, phrase_defined)
        lines.append(f"{'Phrase present in current hit'.ljust(width)}  {'':>8}  {phrase_rate:>8}")

    lines.append("")
    lines.append(coverage_line)

    misses = [o for o in current.outcomes if not o.source_hit]
    if misses:
        lines.append("")
        lines.append("Current misses:")
        lines.extend(f"  - {o.describe()}" for o in misses)

    return "\n".join(lines)

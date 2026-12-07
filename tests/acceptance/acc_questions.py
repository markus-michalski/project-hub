"""Question model and loader for the retrieval acceptance harness (project-hub#155).

A question file is a JSON array. Each entry has:

- ``question``        the natural-language question, used for the manual Claude-level check
- ``query``           the string fed to the search layer (optional; defaults to ``question``)
- ``expected_source`` the note title or attachment file name that holds the answer
- ``expected_phrase`` a phrase that should appear in the matched hit (optional)

The real question file — questions with known answers about a real project — lives OUTSIDE
the repository and is never committed (it would leak client content). :func:`load_questions`
refuses a path inside the repository; the synthetic fixture question set is loaded separately
(see ``acc_fixture``), not through this path.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Question:
    question: str
    query: str
    expected_source: str
    expected_phrase: str = ""

    @classmethod
    def from_dict(cls, data: dict) -> "Question":
        question = str(data.get("question", "")).strip()
        if not question:
            raise ValueError("each entry needs a non-empty 'question'")
        expected_source = str(data.get("expected_source", "")).strip()
        if not expected_source:
            raise ValueError(f"question {question!r} needs a non-empty 'expected_source'")
        query = str(data.get("query") or question).strip()
        expected_phrase = str(data.get("expected_phrase", "")).strip()
        return cls(question=question, query=query, expected_source=expected_source, expected_phrase=expected_phrase)


def questions_from_list(items: Any) -> list[Question]:
    if not isinstance(items, list):
        raise ValueError("a question file must contain a JSON array of question objects")
    questions = []
    for position, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"entry {position} of the question file is not a JSON object: {item!r}")
        questions.append(Question.from_dict(item))
    return questions


def _is_inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def load_questions(path: str | Path, repo_root: str | Path) -> list[Question]:
    """Load and validate questions from an external JSON file.

    A leading ``~`` is expanded, so a quoted or config-sourced ``~/...`` path works.
    Refuses a path that resolves inside ``repo_root``: real questions-with-answers must
    never be committed. Raises ``ValueError`` for an in-repo path or malformed content,
    ``FileNotFoundError`` when the file does not exist.
    """
    path = Path(path).expanduser()
    repo_root = Path(repo_root)
    if _is_inside(path, repo_root):
        raise ValueError(
            f"Refusing to read the question file from inside the repository ({path}). "
            "Questions with real answers must live outside the repo and never be committed. "
            "Pass a path outside it, e.g. ~/.project-hub/acceptance-questions.json."
        )
    if not path.exists():
        raise FileNotFoundError(f"Question file not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    return questions_from_list(data)

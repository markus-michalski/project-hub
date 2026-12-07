"""Unit tests for the retrieval acceptance harness (project-hub#155).

These run in the dedicated ``acceptance`` CI job (``pytest tests/acceptance/``), not in
the default smoke/unit suites. They cover the pure matching logic, the external-path
guard, an end-to-end fixture build against the current search layer, and the baseline
subprocess plumbing.
"""
from __future__ import annotations

import json
from pathlib import Path

import acc_baseline
import acc_fixture
import acc_questions
import acc_runner
import pytest

CURRENT_SERVER_DIR = str(
    Path(__file__).resolve().parents[2] / "servers" / "project-hub-server"
)


# --- question model + external-path guard -------------------------------------------

def test_question_from_dict_defaults_query_to_question():
    q = acc_questions.Question.from_dict(
        {"question": "What colour?", "expected_source": "mail.eml"}
    )
    assert q.query == "What colour?"
    assert q.expected_source == "mail.eml"
    assert q.expected_phrase == ""


def test_question_from_dict_requires_source():
    with pytest.raises(ValueError):
        acc_questions.Question.from_dict({"question": "no source"})


def test_load_questions_rejects_path_inside_repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "sub").mkdir(parents=True)
    inside = repo / "sub" / "questions.json"
    inside.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="inside the repository"):
        acc_questions.load_questions(inside, repo)


def test_load_questions_reads_external_file(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    external = tmp_path / "questions.json"
    external.write_text(
        json.dumps(
            [{"question": "q", "query": "budget", "expected_source": "Budget", "expected_phrase": "20k"}]
        ),
        encoding="utf-8",
    )
    qs = acc_questions.load_questions(external, repo)
    assert len(qs) == 1
    assert qs[0].query == "budget"


# --- pure evaluation ----------------------------------------------------------------

def _result(source_type, name, snippet="", title="", content=""):
    return {
        "source_type": source_type,
        "attachment_name": name if source_type == "attachment" else None,
        "title": title,
        "content": content,
        "snippet": snippet,
    }


def test_evaluate_attachment_source_hit_with_rank_and_phrase():
    q = acc_questions.Question("Q", "violet", "mail.eml", "violet")
    results = [
        _result("note", None, title="other"),
        _result("attachment", "mail.eml", snippet="…brand colour is violet…"),
    ]
    outcome = acc_runner.evaluate(results, q, top_n=5)
    assert outcome.source_hit is True
    assert outcome.rank == 2
    assert outcome.phrase_hit is True


def test_evaluate_miss_when_source_outside_top_n():
    q = acc_questions.Question("Q", "violet", "mail.eml", "violet")
    results = [_result("note", None, title="x")] * 3 + [
        _result("attachment", "mail.eml", snippet="violet")
    ]
    outcome = acc_runner.evaluate(results, q, top_n=3)
    assert outcome.source_hit is False
    assert outcome.rank is None


def test_measure_counts_hits():
    q1 = acc_questions.Question("Q1", "a", "note-a", "")
    q2 = acc_questions.Question("Q2", "b", "missing", "")

    def fake_search(query, project_id=0):
        if query == "a":
            return [_result("note", None, title="note-a")]
        return []

    res = acc_runner.measure(fake_search, [q1, q2], project_id=1, top_n=5)
    assert (res.hits, res.total) == (1, 2)


# --- end-to-end fixture + current search --------------------------------------------

def test_fixture_current_search_finds_every_expected_source(monkeypatch, tmp_path):
    acc_runner.use_home(monkeypatch, tmp_path)
    from tools.db import init_db

    init_db()
    info = acc_fixture.build_fixture()
    from tools.search import search_notes

    qs = acc_fixture.fixture_questions()
    res = acc_runner.measure(search_notes, qs, info.project_id, top_n=5)
    assert res.hits == res.total == len(qs), [o.describe() for o in res.outcomes]


def test_fixture_reports_a_not_readable_attachment(monkeypatch, tmp_path):
    acc_runner.use_home(monkeypatch, tmp_path)
    from tools.db import init_db

    init_db()
    info = acc_fixture.build_fixture()
    from tools.coverage import project_coverage

    cov = project_coverage(info.project_id)
    assert cov["attachments"]["not_readable"] >= 1


# --- baseline subprocess plumbing ---------------------------------------------------

def test_baseline_subprocess_returns_a_result(monkeypatch, tmp_path):
    acc_runner.use_home(monkeypatch, tmp_path)
    from tools.db import init_db

    init_db()
    info = acc_fixture.build_fixture()
    qs = acc_fixture.fixture_questions()
    # Point the "baseline" at the current server dir to exercise the subprocess path
    # without a git checkout; this is plumbing only, not a real before/after.
    res = acc_baseline.measure_baseline(
        CURRENT_SERVER_DIR, str(tmp_path), qs, info.project_id, top_n=5
    )
    assert res.total == len(qs)
    assert 0 <= res.hits <= res.total

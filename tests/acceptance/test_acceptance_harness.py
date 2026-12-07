"""Unit tests for the retrieval acceptance harness (project-hub#155).

CI runs them in the dedicated ``acceptance`` job (``pytest tests/acceptance/``); a bare
``pytest`` collects them too. They are hermetic: every test that touches a database uses a
throwaway HOME. They cover the pure matching logic, the external-path guard, an end-to-end
fixture build against the current search layer, the baseline subprocess plumbing and the
command-line entry point.
"""
from __future__ import annotations

import json
import sqlite3
import tempfile
from pathlib import Path

import acc_baseline
import acc_fixture
import acc_questions
import acc_runner
import pytest
import run_acceptance

CURRENT_SERVER_DIR = str(
    Path(__file__).resolve().parents[2] / "servers" / "project-hub-server"
)


def _trigram_supported() -> bool:
    """True if this Python's SQLite has FTS5 with the trigram tokenizer (>= 3.34)."""
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE VIRTUAL TABLE t USING fts5(x, tokenize='trigram')")
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        conn.close()


# Tests whose answers are reachable only through the full-text index. They skip on an older
# SQLite; CI still notices such a runner, because the fixture run itself then exits with an
# error.
requires_fts = pytest.mark.skipif(
    not _trigram_supported(), reason="SQLite build lacks FTS5/trigram (< 3.34)"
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

@requires_fts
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


def _fake_server(tmp_path, search_body: str) -> str:
    """A minimal server dir whose tools/search.py has ``search_body`` as its source."""
    server = tmp_path / "fake-server"
    (server / "tools").mkdir(parents=True)
    (server / "tools" / "__init__.py").write_text("", encoding="utf-8")
    (server / "tools" / "search.py").write_text(search_body, encoding="utf-8")
    return str(server)


_ONE_QUESTION = [acc_questions.Question("Q", "anything", "somewhere", "")]


def test_baseline_without_search_notes_raises_runtime_error(tmp_path):
    server = _fake_server(tmp_path, "def other():\n    return []\n")
    with pytest.raises(RuntimeError, match="baseline search subprocess failed"):
        acc_baseline.measure_baseline(server, str(tmp_path), _ONE_QUESTION, 1, top_n=5)


def test_baseline_with_noise_on_stdout_raises_runtime_error(tmp_path):
    server = _fake_server(
        tmp_path, "def search_notes(query, project_id=0):\n    print('noise')\n    return []\n"
    )
    with pytest.raises(RuntimeError, match="not valid JSON"):
        acc_baseline.measure_baseline(server, str(tmp_path), _ONE_QUESTION, 1, top_n=5)


def test_baseline_over_an_empty_database_is_all_miss(monkeypatch, tmp_path):
    acc_runner.use_home(monkeypatch, tmp_path)
    from tools.db import init_db

    init_db()
    qs = acc_fixture.fixture_questions()
    res = acc_baseline.measure_baseline(CURRENT_SERVER_DIR, str(tmp_path), qs, 1, top_n=5)
    assert (res.hits, res.total) == (0, len(qs))


# --- external-path guard: resolved paths (symlinks, "..") ---------------------------

_VALID = json.dumps([{"question": "q", "expected_source": "s"}])


def _symlink_or_skip(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("this platform cannot create symlinks")


def test_load_questions_rejects_dotdot_path_resolving_inside_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "questions.json").write_text(_VALID, encoding="utf-8")
    (tmp_path / "outside").mkdir()
    sneaky = tmp_path / "outside" / ".." / "repo" / "questions.json"
    with pytest.raises(ValueError, match="inside the repository"):
        acc_questions.load_questions(sneaky, repo)


def test_load_questions_allows_dotdot_path_resolving_outside_repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "sub").mkdir(parents=True)
    (tmp_path / "questions.json").write_text(_VALID, encoding="utf-8")
    path = repo / "sub" / ".." / ".." / "questions.json"
    assert len(acc_questions.load_questions(path, repo)) == 1


def test_load_questions_rejects_outside_symlink_into_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    target = repo / "questions.json"
    target.write_text(_VALID, encoding="utf-8")
    link = tmp_path / "link.json"
    _symlink_or_skip(link, target)
    with pytest.raises(ValueError, match="inside the repository"):
        acc_questions.load_questions(link, repo)


def test_load_questions_allows_repo_symlink_pointing_outside(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    target = tmp_path / "questions.json"
    target.write_text(_VALID, encoding="utf-8")
    link = repo / "link.json"
    _symlink_or_skip(link, target)
    assert len(acc_questions.load_questions(link, repo)) == 1


def test_load_questions_expands_user(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    (home / "questions.json").write_text(_VALID, encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    assert len(acc_questions.load_questions("~/questions.json", repo)) == 1


def test_questions_from_list_rejects_non_object_item():
    with pytest.raises(ValueError, match="JSON object"):
        acc_questions.questions_from_list(["just a string"])


# --- evaluate: top-N boundary and full-text phrase check ------------------------------

def test_evaluate_match_at_exactly_top_n_is_a_hit():
    q = acc_questions.Question("Q", "x", "target", "")
    results = [_result("note", None, title="other")] * 2 + [_result("note", None, title="target")]
    outcome = acc_runner.evaluate(results, q, top_n=3)
    assert (outcome.source_hit, outcome.rank) == (True, 3)


def test_evaluate_match_one_past_top_n_is_a_miss():
    q = acc_questions.Question("Q", "x", "target", "")
    results = [_result("note", None, title="other")] * 3 + [_result("note", None, title="target")]
    outcome = acc_runner.evaluate(results, q, top_n=3)
    assert (outcome.source_hit, outcome.rank) == (False, None)


def test_evaluate_finds_phrase_in_full_attachment_text_beyond_snippet():
    q = acc_questions.Question("Q", "colour", "mail.eml", "signed off by the CFO")
    results = [_result("attachment", "mail.eml", snippet="…brand colour is violet…")]
    full_text = "brand colour is violet. " + "filler " * 200 + "Signed off by the CFO."
    outcome = acc_runner.evaluate(results, q, top_n=5, text_of=lambda r: full_text)
    assert outcome.phrase_hit is True


@requires_fts
def test_attachment_text_reads_the_whole_extracted_attachment(monkeypatch, tmp_path):
    acc_runner.use_home(monkeypatch, tmp_path)
    from tools.db import init_db

    init_db()
    info = acc_fixture.build_fixture()
    from tools.search import search_notes

    hits = [r for r in search_notes("brand colour", info.project_id) if r["source_type"] == "attachment"]
    assert hits, "the fixture mail must be found through its attachment text"
    # The sign-off is far from the query term: outside the snippet, inside the full text.
    assert "including the checkout" not in hits[0]["snippet"]
    assert "including the checkout" in acc_runner.attachment_text(hits[0])


def test_attachment_text_is_empty_for_a_note_hit():
    assert acc_runner.attachment_text(_result("note", None, title="a note")) == ""


def _attachment_hit(name: str) -> dict:
    hit = _result("attachment", name)
    hit["id"] = 1
    return hit


def test_attachment_text_is_empty_when_the_text_file_is_gone(monkeypatch, tmp_path):
    import tools.attachments as attachments

    gone = tmp_path / "gone.md"
    monkeypatch.setattr(
        attachments, "list_attachments", lambda note_id: [{"name": "a.pdf", "text_path": str(gone)}]
    )
    assert acc_runner.attachment_text(_attachment_hit("a.pdf")) == ""


def test_attachment_text_is_empty_when_no_entry_matches(monkeypatch, tmp_path):
    import tools.attachments as attachments

    other = tmp_path / "other.md"
    other.write_text("text of another attachment", encoding="utf-8")
    monkeypatch.setattr(
        attachments, "list_attachments", lambda note_id: [{"name": "other.pdf", "text_path": str(other)}]
    )
    assert acc_runner.attachment_text(_attachment_hit("a.pdf")) == ""


# --- command line -----------------------------------------------------------------------

def _home_and_tmp(monkeypatch, tmp_path) -> Path:
    """Point the CLI's HOME and its temp directories into ``tmp_path``."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    temp_root = tmp_path / "tmp"
    temp_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp_root))
    return temp_root


@requires_fts
def test_cli_fixture_reaches_full_hit_rate_and_removes_its_temp_home(monkeypatch, tmp_path, capsys):
    temp_root = _home_and_tmp(monkeypatch, tmp_path)
    assert run_acceptance.main(["--fixture"]) == 0
    assert "3/3 (100%)" in capsys.readouterr().out
    assert list(temp_root.glob("ph-acceptance-*")) == []


def test_cli_fixture_without_index_fails_with_a_clear_message(monkeypatch, tmp_path, capsys):
    _home_and_tmp(monkeypatch, tmp_path)
    import tools.search_index as search_index

    monkeypatch.setattr(search_index, "index_available", lambda: False)
    assert run_acceptance.main(["--fixture"]) == 2
    assert "full-text index" in capsys.readouterr().err


def test_cli_questions_requires_project_id(capsys):
    assert run_acceptance.main(["--questions", "/nonexistent/questions.json"]) == 2
    assert "--project-id" in capsys.readouterr().err


def test_cli_refuses_a_question_file_inside_the_repo(capsys):
    inside = Path(run_acceptance.__file__).with_name("fixture_questions.json")
    assert run_acceptance.main(["--questions", str(inside), "--project-id", "1"]) == 2
    assert "inside the repository" in capsys.readouterr().err


def test_cli_malformed_question_file_is_a_clean_error(monkeypatch, tmp_path, capsys):
    _home_and_tmp(monkeypatch, tmp_path)
    bad = tmp_path / "questions.json"
    bad.write_text(json.dumps(["not an object"]), encoding="utf-8")
    assert run_acceptance.main(["--questions", str(bad), "--project-id", "1"]) == 2
    assert "JSON object" in capsys.readouterr().err


@requires_fts
def test_cli_broken_baseline_checkout_is_a_clean_error(monkeypatch, tmp_path, capsys):
    _home_and_tmp(monkeypatch, tmp_path)
    checkout = tmp_path / "broken-baseline"
    tools_dir = checkout / "servers" / "project-hub-server" / "tools"
    tools_dir.mkdir(parents=True)
    (tools_dir / "__init__.py").write_text("", encoding="utf-8")
    (tools_dir / "search.py").write_text("def other():\n    return []\n", encoding="utf-8")
    assert run_acceptance.main(["--fixture", "--baseline-path", str(checkout)]) == 2
    assert "baseline search subprocess failed" in capsys.readouterr().err


def test_cli_baseline_path_without_server_dir_fails(monkeypatch, tmp_path, capsys):
    _home_and_tmp(monkeypatch, tmp_path)
    empty = tmp_path / "not-a-checkout"
    empty.mkdir()
    assert run_acceptance.main(["--fixture", "--baseline-path", str(empty)]) == 2
    assert "no server dir" in capsys.readouterr().err

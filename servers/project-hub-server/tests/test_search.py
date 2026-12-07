"""Tests for cross-project search (notes and contacts)."""
import pytest
from tools.contacts import add_contact
from tools.notes import add_note
from tools.projects import create_project
from tools.search import search_contacts, search_notes


@pytest.fixture
def projects(tmp_path, monkeypatch):
    monkeypatch.setattr("tools.projects.get_docs_root", lambda: tmp_path)
    p1 = create_project("Alpha Project")
    p2 = create_project("Beta Project")
    return p1, p2


# ---------------------------------------------------------------------------
# search_notes
# ---------------------------------------------------------------------------

def test_search_notes_by_title(projects):
    p1, _ = projects
    add_note(p1["id"], title="Budget Review Q1", content="Numbers look good.")
    add_note(p1["id"], title="Meeting Minutes", content="Discussed timelines.")

    results = search_notes("Budget")
    assert len(results) == 1
    assert results[0]["title"] == "Budget Review Q1"


def test_search_notes_by_content(projects):
    p1, _ = projects
    add_note(p1["id"], title="Status Update", content="Project is on track for go-live.")

    results = search_notes("go-live")
    assert len(results) == 1


def test_search_notes_case_insensitive(projects):
    p1, _ = projects
    add_note(p1["id"], title="Risk Assessment", content="Low risk.")

    assert search_notes("risk assessment") != []
    assert search_notes("RISK ASSESSMENT") != []


def test_search_notes_across_projects(projects):
    p1, p2 = projects
    add_note(p1["id"], title="Alpha Note", content="shared keyword here")
    add_note(p2["id"], title="Beta Note", content="shared keyword here")

    results = search_notes("shared keyword")
    assert len(results) == 2


def test_search_notes_filter_by_project_id(projects):
    p1, p2 = projects
    add_note(p1["id"], title="P1 Note", content="unique term xyz")
    add_note(p2["id"], title="P2 Note", content="unique term xyz")

    results = search_notes("unique term xyz", project_id=p1["id"])
    assert len(results) == 1
    assert results[0]["title"] == "P1 Note"


def test_search_notes_empty_query_returns_empty(projects):
    p1, _ = projects
    add_note(p1["id"], title="Some Note", content="Some content.")

    assert search_notes("") == []


def test_search_notes_no_match_returns_empty(projects):
    p1, _ = projects
    add_note(p1["id"], title="Note", content="Content.")

    assert search_notes("absolutely-no-match-xyz") == []


# ---------------------------------------------------------------------------
# search_contacts
# ---------------------------------------------------------------------------

def test_search_contacts_by_name(projects):
    p1, _ = projects
    add_contact(p1["id"], name="Maria Schmidt", role="PM")
    add_contact(p1["id"], name="John Doe", role="Dev")

    results = search_contacts("Maria")
    assert len(results) == 1
    assert results[0]["name"] == "Maria Schmidt"


def test_search_contacts_by_role(projects):
    p1, _ = projects
    add_contact(p1["id"], name="Alice", role="Tech Lead")

    results = search_contacts("Tech Lead")
    assert len(results) == 1


def test_search_contacts_by_email(projects):
    p1, _ = projects
    add_contact(p1["id"], name="Bob", email="bob@example.com")

    results = search_contacts("bob@example.com")
    assert len(results) == 1


def test_search_contacts_by_company(projects):
    p1, _ = projects
    add_contact(p1["id"], name="Eve", company="ACME Corp")

    results = search_contacts("ACME")
    assert len(results) == 1


def test_search_contacts_case_insensitive(projects):
    p1, _ = projects
    add_contact(p1["id"], name="Franz Kafka")

    assert search_contacts("franz kafka") != []
    assert search_contacts("FRANZ KAFKA") != []


def test_search_contacts_across_projects(projects):
    p1, p2 = projects
    add_contact(p1["id"], name="Shared Name", company="Same Corp")
    add_contact(p2["id"], name="Other Person", company="Same Corp")

    results = search_contacts("Same Corp")
    assert len(results) == 2


def test_search_contacts_filter_by_project_id(projects):
    p1, p2 = projects
    add_contact(p1["id"], name="P1 Contact", company="Corp X")
    add_contact(p2["id"], name="P2 Contact", company="Corp X")

    results = search_contacts("Corp X", project_id=p1["id"])
    assert len(results) == 1
    assert results[0]["name"] == "P1 Contact"


def test_search_contacts_empty_query_returns_empty(projects):
    p1, _ = projects
    add_contact(p1["id"], name="Someone")

    assert search_contacts("") == []


# ---------------------------------------------------------------------------
# search_notes on the FTS index: snippets, source, ranking (project-hub#152)
# ---------------------------------------------------------------------------

import tempfile  # noqa: E402
from pathlib import Path  # noqa: E402

from tools.attachments import attach_file  # noqa: E402

_HOME = Path(tempfile.gettempdir()).resolve()


def _attach_md(note_id: int, tmp_path: Path, name: str, text: str) -> None:
    src = tmp_path / name
    src.write_text(text, encoding="utf-8")
    attach_file(note_id, str(src), home_override=_HOME)


def test_results_carry_source_and_snippet(projects):
    p1, _ = projects
    add_note(p1["id"], "Budget Review Q1", "Numbers look good for the quarter.")

    results = search_notes("Budget")

    assert len(results) == 1
    r = results[0]
    # Existing keys stay (skills keep working)...
    assert r["title"] == "Budget Review Q1"
    assert r["project_name"] == "Alpha Project"
    # ...plus the new source + snippet keys.
    assert r["source_type"] == "note"
    assert r["attachment_name"] is None
    assert "Budget" in r["snippet"]


@pytest.mark.fts
def test_match_only_in_attachment_returns_attachment_source(projects, tmp_path):
    p1, _ = projects
    note = add_note(p1["id"], "Kickoff", "nothing relevant in the body")
    _attach_md(note["id"], tmp_path, "contract.md", "Entscheidung: Teilzahlungsmodell gewaehlt.")

    results = search_notes("Teilzahlungsmodell")

    assert len(results) == 1
    r = results[0]
    assert r["id"] == note["id"]          # the owning note is returned...
    assert r["source_type"] == "attachment"
    assert r["attachment_name"] == "contract.md"  # ...with the attachment as the source
    assert "Teilzahlungsmodell" in r["snippet"].replace("…", "")


@pytest.mark.fts
def test_note_and_attachment_both_match_yield_two_sources(projects, tmp_path):
    p1, _ = projects
    note = add_note(p1["id"], "Angebot", "Das Angebot liegt vor.")
    _attach_md(note["id"], tmp_path, "angebot.md", "Angebot im Detail beschrieben.")

    results = search_notes("Angebot")

    sources = sorted(r["source_type"] for r in results)
    assert sources == ["attachment", "note"]
    assert all(r["id"] == note["id"] for r in results)


def test_special_characters_are_matched_literally(projects):
    p1, _ = projects
    add_note(p1["id"], "Quotes", 'he said foo"bar and a OR b')

    # FTS5 syntax characters are matched as literal text, never raise, and still find the note.
    assert [r["title"] for r in search_notes('foo"bar')] == ["Quotes"]
    assert [r["title"] for r in search_notes("a OR")] == ["Quotes"]
    # `*` is literal, not a prefix operator: "said*" does not occur in the text.
    assert search_notes("said*") == []


def test_surrounding_whitespace_is_ignored(projects):
    p1, _ = projects
    add_note(p1["id"], "Risk Assessment", "Low risk.")

    assert [r["title"] for r in search_notes("  risk  ")] == ["Risk Assessment"]
    # Short-query (LIKE) path too: " ri " only matches once trimmed to "ri".
    assert [r["title"] for r in search_notes(" ri ")] == ["Risk Assessment"]


@pytest.mark.fts
def test_ranking_relevance_then_newest(projects):
    p1, _ = projects
    # Two notes match "alpha"; the denser match should rank first regardless of age.
    add_note(p1["id"], "Older dense", "alpha alpha alpha everywhere alpha")
    add_note(p1["id"], "Newer sparse", "just one alpha here")

    results = search_notes("alpha")
    assert [r["title"] for r in results][0] == "Older dense"


def test_short_query_falls_back_to_like(projects):
    p1, _ = projects
    add_note(p1["id"], "AB test", "contains AB inside")

    # Under the trigram minimum (3 chars): LIKE fallback still finds the substring.
    results = search_notes("AB")
    assert any("AB" in r["title"] or "AB" in r["content"] for r in results)


def test_scope_all_vs_project(projects):
    p1, p2 = projects
    add_note(p1["id"], "P1", "scope-shared-term")
    add_note(p2["id"], "P2", "scope-shared-term")

    assert len(search_notes("scope-shared-term")) == 2
    scoped = search_notes("scope-shared-term", project_id=p1["id"])
    assert len(scoped) == 1 and scoped[0]["project_name"] == "Alpha Project"


def test_like_fallback_when_index_unavailable(projects, monkeypatch):
    p1, _ = projects
    add_note(p1["id"], "Fallback Note", "find-me-without-index term")

    monkeypatch.setattr("tools.search.index_available", lambda: False)
    results = search_notes("find-me-without-index")

    assert len(results) == 1
    r = results[0]
    assert r["title"] == "Fallback Note"
    # Uniform shape even on the fallback path.
    assert r["source_type"] == "note"
    assert r["attachment_name"] is None
    assert "source_type" in r and "snippet" in r

"""Synthetic fixture project for the acceptance harness (project-hub#155).

Builds a small, fully synthetic project — no real data — through the real MCP tool
functions (``create_project`` / ``add_note`` / ``attach_file``), so extraction, the
full-text index and the overview run exactly as in production. The fixture reproduces the
epic's original failure shape: a decision that lives only in an attached mail, invisible to
the pre-index note-only search.

``HOME`` must already be redirected to a throwaway directory (``acc_runner.use_home`` /
``use_home_env``) and ``init_db()`` must have run before :func:`build_fixture` is called;
the project, docs folder and attachment sources all land under that HOME.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from acc_questions import Question, questions_from_list

FIXTURE_QUESTIONS_PATH = Path(__file__).with_name("fixture_questions.json")

_DECISION_EML = """\
From: pm@example.com
To: client@example.com
Subject: Design decision
Date: Mon, 01 Dec 2026 10:00:00 +0000

Hi team,

We decided the brand colour is violet (#6f42c1). Please use it consistently across the
whole site, including the checkout.

Best,
PM
"""

_SCOPE_MD = """\
# Scope notes

The newsletter and the contact form are in scope for the first release.

The sitemap feature is explicitly out of scope for this release and moves to a later phase.
"""

# A minimal (not necessarily valid) PNG: the extractor classifies by extension, so any bytes
# with a .png name are recorded as an unreadable image — enough to exercise the #154 coverage
# "not readable" count without shipping a real binary asset.
_LOGO_PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452")


@dataclass
class FixtureInfo:
    project_id: int
    project_name: str


def fixture_questions() -> list[Question]:
    """The synthetic question set shipped with the fixture.

    Loaded directly (not via ``acc_questions.load_questions``, whose in-repo guard would
    reject it): these questions are synthetic and committed on purpose, unlike a real
    question file.
    """
    import json

    data = json.loads(FIXTURE_QUESTIONS_PATH.read_text(encoding="utf-8"))
    return questions_from_list(data)


def _write_sources() -> dict[str, str]:
    """Write the attachment source files under HOME (outside any dotfile path, as the
    attachment path-traversal guard requires) and return name -> absolute path."""
    src_dir = Path.home() / "fixture_sources"
    src_dir.mkdir(parents=True, exist_ok=True)
    eml = src_dir / "design-decision.eml"
    eml.write_text(_DECISION_EML, encoding="utf-8")
    scope = src_dir / "scope.md"
    scope.write_text(_SCOPE_MD, encoding="utf-8")
    logo = src_dir / "logo.png"
    logo.write_bytes(_LOGO_PNG)
    return {"eml": str(eml), "scope": str(scope), "logo": str(logo)}


def build_fixture() -> FixtureInfo:
    from tools.attachments import attach_file
    from tools.notes import add_note
    from tools.projects import create_project

    project = create_project("Acceptance Fixture", description="Synthetic retrieval fixture (#155)")
    if "error" in project:
        raise RuntimeError(f"fixture project creation failed: {project['error']}")
    project_id = project["id"]

    sources = _write_sources()

    # Answer lives ONLY in the attached mail — a note-only search cannot reach it.
    kickoff = add_note(
        project_id,
        "Kickoff meeting",
        "Kickoff with the client. Introductions, roles and a rough timeline. No decisions "
        "were recorded in this note itself.",
        note_type="meeting-notes",
    )
    attach_file(kickoff["id"], sources["eml"])

    # Answer lives in the note content itself — reachable by both baseline and current.
    add_note(
        project_id,
        "Budget approval",
        "Budget approved at 20k EUR for the first phase, signed off by the client.",
        note_type="decision",
    )

    # One answer in an extracted attachment, plus an unreadable image for coverage.
    scope = add_note(
        project_id,
        "Scope discussion",
        "We reviewed the feature list and agreed on priorities for the first release.",
        note_type="note",
    )
    attach_file(scope["id"], sources["scope"])
    attach_file(scope["id"], sources["logo"])

    return FixtureInfo(project_id=project_id, project_name=project["name"])

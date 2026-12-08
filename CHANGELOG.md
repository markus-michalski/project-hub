# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- opt-in OCR for image attachments via RapidOCR (config `ocr_images`, off by default). A
  newly attached raster image (`.png`/`.jpg`/`.webp`/`.gif`/`.bmp`/`.tiff`; `.svg`/`.heic`
  stay unread) gets a `<name>.ocr.md` sibling of machine-read text with a new `text_status`
  `ocr`, clearly marked as unverified; CJK-only and low-confidence lines are filtered out.
  The text is indexed and findable, with search results, coverage and the overview labelling
  it as OCR (`is_ocr`), never as verified content. The backend is loaded lazily like
  MarkItDown and is an optional dependency (`requirements-ocr.txt`, ~214 MB); when it is
  missing or broken the image degrades to `image` with a stderr warning and attaching never
  fails. `reextract-attachments` OCRs images stored before the feature was enabled (#167)
- extract `.eml` attachments into clean text (header block, decoded body, inner
  attachment text, forwarded mails) instead of MarkItDown's raw MIME dump, with
  visible caps on body size and attachment sections; no sibling on parse failure,
  never a raw dump (#148)
- record a reading status (extracted/failed/image/unsupported/empty), text path and
  SHA-256 content hash per attachment, with a duplicate-of hint for repeated bytes (#149)
- full-text index (SQLite FTS5, trigram tokenizer) over note titles/content and
  extracted attachment text, so a substring finds a compound word and a decision buried
  in a mail or PDF is searchable; kept in sync on note/attachment changes, project import
  and project deletion, built and backfilled once at startup for existing databases (a
  failed build is rolled back and retried on the next start), and fail-closed to the old
  `LIKE` search where FTS5/trigram is unavailable, including a database opened on a machine
  with an older SQLite; updating the index never fails a note or attachment write, and an
  index that missed a write (a failed update, or a shared database edited on a machine
  that cannot use it) is not used until the next start rebuilds it (#150)
- `reextract-attachments` skill and `tool_reextract_attachments` to bring attachments
  stored before the clean extraction up to date: replaces raw-dump/stale text siblings
  with clean text, fills in reading status and SHA-256, retries attachments whose
  extraction failed earlier, and refreshes the index. Dry run by default; never modifies an
  original or a `<name>.md` slot that is a real attachment or holds a file the plugin did
  not generate; a missing original is reported, not raised; a re-run changes no stored
  data (#151)
- generated per-project overview file (`_overview.md` in the project's docs folder,
  marked "do not edit") listing every note and attachment with date, type, owner note,
  path and reading status; files whose text could not be read (image, failed, unsupported,
  unknown) are grouped in a "Nicht lesbar" section up top with counts, duplicate files
  (same SHA-256) are marked, and the file is free of timestamps so the same project state
  always renders identical bytes. Regenerated automatically after every note/attachment
  change and on demand via `tool_generate_overview`; a project without a docs folder is a
  clear no-op, never a crash (#153)
- `tool_project_coverage` reports what a project's search and resume actually cover: notes
  total vs. indexed, attachments total / with readable text / not readable (with a per-status
  breakdown and the list of unreadable files), and whether the full-text index or the `LIKE`
  fallback is in use, plus a ready-to-print coverage line. The search, resume and summarize
  skills now print the coverage line and forbid claiming absence ("keine Entscheidung",
  "nothing found") without it — a zero-hit search names the files whose text could not be
  read and says when attachment text was not searched at all (#154)
- retrieval acceptance harness (`tests/acceptance/`): a runner that measures how often a
  question's expected source is among the top-N search hits, comparing the current checkout
  against the pre-epic baseline tag (run from a separate checkout) side by side and printing
  the #154 coverage numbers; a synthetic fixture project and a dedicated CI job exercise it
  on every push, the real question file stays outside the repo (the runner refuses an in-repo
  path), and the procedure documents the manual Claude-level citation check (#155)

### Changed
- `tool_search_notes` / the search skill now query the full-text index: matches in
  extracted attachment text are found too, each hit carries its source (note or the
  attachment's file name) and a snippet, and results are ranked by relevance (newest note
  as the tie-breaker) instead of strictly newest first. A note can appear once per matching
  source. Queries under three characters, or any query when the index is unavailable or
  cannot be read, keep the previous title/content substring search, newest first. User input
  is trimmed and quoted, so special characters never cause a search error. Existing result
  keys are unchanged; the meeting-prep skill shows each note once (#152)
- `tool_remove_attachment` now requires `confirm=True` (no default, a real boolean: `"yes"`
  or `1` are rejected) and refuses anything else before touching the note, because removing
  an attachment deletes the file and its extracted text for good and the attachment is often
  the only copy. The edit-note skill asks a yes/no question naming the attachment, in its
  own message, before passing it. The database, search index and overview are updated before
  the files are deleted, so a failed deletion leaves a recoverable file instead of a
  reference to a deleted one, and the error names every path left on disk. Callers of the
  MCP tool must pass `confirm=True` (#126)
- `tool_delete_project` now requires `confirm=True` (no default, a real boolean) and refuses
  anything else before looking up the project: it deletes the notes, contacts and the whole
  docs folder with every attachment. `tool_import_project` with `merge_strategy="overwrite"`
  needs `confirm=True` too, because it deletes the existing project the same way and the
  export contains no attachments. The compose skill first tries `skip`, and only on a conflict
  asks a yes/no question naming the project before overwriting; delete-testdata confirms
  through its `zz-sandbox-` prefix gate. Callers of these tools must pass `confirm=True` (#163)

### Deprecated
- Nothing yet

### Removed
- Nothing yet

### Fixed
- Tool errors now reach the model with their reason ("File not found: …", "Note not found:
  …", the paths of files that could not be deleted) instead of only "Error executing tool
  <name>". Every tool turns an anticipated `ValueError` or `OSError` into a tool error with
  the same text; other exceptions stay hidden as before and the original is logged with
  its traceback. Read-only tools carry the MCP `readOnlyHint` annotation and the tools that
  delete data for good an explicit `destructiveHint`, so a client can tell them apart (#165)
- Deleting a note no longer leaves its attachment files on disk with nothing pointing at
  them. `tool_delete_note` refuses while the note still has attachments whose file exists
  and that no other note points at, and names them; remove them first with
  `tool_remove_attachment` after confirming each one. Notes without such attachments are
  deleted as before (#164)
- Importing a project no longer copies the notes' attachment entries: they pointed at the
  source project's files, and removing such an attachment from the imported note deleted
  the original. `tool_remove_attachment` now never deletes a file another note still points
  at; it drops only the reference and lists the file under `kept_referenced_files`.
  `tool_delete_project` still removes the whole docs folder, including files that a note
  imported into another project before this fix may still point at (#164)

### Security
- Nothing yet

## [2.7.1] - 2026-09-17

### Fixed
- include shared contacts and stop hiding known roles behind "[?]" (#137)

## [2.7.0] - 2026-09-15

### Added
- add meeting agenda preparation skill (#135)

### Changed
- bump the pip-all group with 2 updates (#130)
- bump the pip-all group with 3 updates (#129)
- update ruff requirement in the pip-all group (#128)
- bump the pip-all group with 2 updates (#127)

### Fixed
- preserve source files on note import (#136)

## [2.6.1] - 2026-07-30

### Changed
- added worktrees to gitignore
- bump the pip-all group with 2 updates (#119)
- bump actions/checkout in the actions-all group (#118)

### Fixed
- search before declaring contacts unknown (#122) (#125)
- migrate to mcp 2.x MCPServer, repair stale-venv detection (#124)

## [2.6.0] - 2026-07-27

### Added
- add handover skill + merchant-onboarding template (#120)

### Fixed
- correct status filter, paginate all lists, handle unmatched roles (#121)

## [2.5.1] - 2026-07-25

### Fixed
- repair report filename collision, setup config guard, new-project types, configure write-order (#117)
- resolve project type label via list-types call (#114)
- tighten argument parsing and fix doc drift in SKILL.md (#113)
- resolve Step 0 interpreter contradiction and report-template ambiguity (#111)
- complete skill inventory and fix namespacing/argument-hint inconsistencies (#110)
- fix new-project handoff and cross-file type visibility (#109)
- fix db_path warning duplication, template leakage, and MCP wrapping doc drift (#107)
- harden completion-marker detection and overdue precedence (#106)
- correct argument routing, generic-knowledge claims, and not-found fallback (#105)
- create docs_path on import and use delete_project for overwrite (#104)
- store file_path in DB and delete companion file on note delete (#103)
- fix Session Pattern and document type/project_type asymmetry (#102)
- fix contact visibility, pagination, and status gaps (#91)
- harden UPDATE/DELETE/SYNC confirmation flows and clarify project-type resolution (#100)
- remove scope/id ambiguities in search skill and add regression guards (#99)
- guard no-project handling, paginate contacts (#98)
- guard no-project save/import paths, fix stale docs (#97)
- scope note lookup to active project, fix agenda/type-change gaps (#95)
- fix type inference order, tilde paths, duplicate tip (#94)
- close duplicate-warning gaps found in skill review (#92)
- add status fallback, page dedupe, clarify edge cases (#90)
- use tool_get_all_knowledge, exclude shared contacts from split (#89)
- wire contact persistence, fix error-handling note (#85)
- return structured error on duplicate project name instead of raw exception (#86)

## [2.5.0] - 2026-07-24

### Added
- add zz-sandbox testdata skills and tool_delete_project (#82)
- generate .md sibling on attach (#78)

### Changed
- bump the pip-all group with 2 updates (#81)
- bump actions/setup-python in the actions-all group (#80)
- bump the pip-all group across 1 directory with 4 updates (#60)

### Fixed
- disambiguate colliding attachment names (#79)
- persist unicode content safely and prevent orphaned rows (#75) (#77)
- normalize names before duplicate detection (#76)

## [2.4.1] - 2026-07-16

### Fixed
- db_path cloud-sync warning, docs_root default, script quoting, dev deps (#71) (#74)
- resolve knowledge template root via ${CLAUDE_PLUGIN_ROOT} (#70) (#73)
- resolve Python via py -3 fallback on Store-alias-blocked devices (#69) (#72)

## [2.4.0] - 2026-07-16

### Added
- include project links in export/import (#64) (#67)
- show project relations in dashboard/report output (#63) (#66)
- add project-to-project relations (#59) (#65)

### Changed
- add marketplace install method, fix stale resume session pattern (#58)
- bump the actions-all group across 1 directory with 2 updates (#54)
- bump the pip-all group across 1 directory with 3 updates (#53)

### Fixed
- launch MCP server on native Windows without WSL (#68)
- check for existing contacts before creating a new one (#62)
- correct type annotation for fields dict in tool_update_contact

## [2.3.1] - 2026-06-17

### Fixed
- prevent duplicate entries when shared contact already exists (#51)

## [2.3.0] - 2026-06-17

### Added
- add shared/global contact directory across projects (#50)

### Changed
- bump actions/checkout (#45)
- bump the pip-all group across 1 directory with 3 updates (#48)

## [2.2.2] - 2026-06-12

### Changed
- bump the pip-all group with 2 updates (#44)

### Fixed
- load all notes instead of hardcoded limit=5 (#47)

## [2.2.1] - 2026-05-27

### Changed
- bump the pip-all group with 2 updates (#41)

### Fixed
- repair updated_at migration for legacy notes databases (#43)

## [2.2.0] - 2026-05-19

### Added
- add fillable project-type templates with import support (#40)

### Changed
- bump the pip-all group with 3 updates (#39)
- bump the pip-all group with 3 updates (#38)
- simplify README, link to wiki documentation
- bump the pip-all group with 8 updates (#37)
- bump the actions-all group with 2 updates (#36)
- switch to PolyForm NC 1.0.0 license + full governance setup

## [2.1.0] - 2026-05-04

### Added
- static HTML report export (issue #26) (#33)
- multi-user support — shared DB path + export/import (Phase 1) (#32)
- file attachments for notes (#31)
- add custom user-defined project types (#30)
- auto-export notes as markdown files to docs_path subfolders (#29)
- Phase 3 — DB + Knowledge (closes #11, #12, #13, #14) (#27)
- Phase 2 — Skills Gap (session-start, next-step, configure, haiku-migration) (#22)
- add CLAUDE.md and smoke test suite (phase 1, closes #2, closes #4)

### Changed
- feat!: Phase 4 — Governance + Scalability (closes #15, #16, #17) (#28)
- add .claude/settings.local.json to .gitignore
- fix import sorting in new test files (ruff I001)
- unit tests contacts/knowledge/search + mypy clean (closes #5, closes #6)
- fix import sorting violations flagged by ruff I rule
- migrate to pyproject.toml, close #3

### Fixed
- always sync deps via pip install, remove partial dep-check (#35)

## [1.5.1] - 2026-04-26

### Changed
- require explicit hub/client context in skill triggers

## [1.5.0] - 2026-04-15

### Added
- audit improvements — reliability, new features, tests

### Changed
- pin actions to versions with Node.js 24 support
- add GitHub Actions workflow with ruff + pytest matrix

## [1.4.0] - 2026-04-14

### Added
- install knowledge templates for all project types with user selection
- add knowledge templates for all project types

## [1.3.2] - 2026-04-14

### Fixed
- add env fallback for CLAUDE_PLUGIN_ROOT to suppress doctor warning

## [1.3.1] - 2026-04-14

### Fixed
- use Python to copy knowledge templates instead of ${CLAUDE_PLUGIN_ROOT} in bash

## [1.3.0] - 2026-04-14

### Added
- add knowledge management system

## [1.1.0] - 2026-04-13

### Added
- add config.yaml support for docs_root, db_path, user and language
- add /setup skill for first-time installation

### Changed
- add marketplace.json for /add marketplace installer
- feat!: rebuild as project-hub plugin with MCP server and skills
- Revise CHANGELOG for version 1.0.0 release

## [1.0.0] - 2025-11-24

### Changed
- Reset CHANGELOG to unreleased state
- Remove release script (belongs in script_collection)
- Prepare for public release
- Restructure plugins for project assistant use cases
- Initialize project management agents repository

### Fixed
- Correct Unreleased link in CHANGELOG

### Added
- Initial release with 11 specialized project management agents
- Core agents:
  - Document Analyst: Analyze and summarize project documents
  - Timeline Planner: Create timelines and manage dependencies
  - Meeting Facilitator: Prepare agendas and meeting documentation
  - Report Generator: Generate status reports and dashboards
  - Task Coordinator: Track action items and coordinate tasks
  - Decision Tracker: Document decisions using ADR format
- Extended agents:
  - Stakeholder Communicator: Craft targeted stakeholder communication
  - Risk Manager: Identify, assess, and mitigate project risks
  - Budget Tracker: Plan and track project budgets
  - Quality Assurance: Define quality standards and testing strategies
  - Knowledge Manager: Capture and organize organizational knowledge
- All-in-One assistant combining all 11 specialized agents
- Complete documentation with usage examples
- MIT License
- Comprehensive README with installation instructions

[Unreleased]: https://github.com/markus-michalski/project-hub/compare/v2.7.1...HEAD
[1.0.0]: https://github.com/markus-michalski/claude-agents-project-management/releases/tag/v1.0.0
[1.1.0]: https://github.com/markus-michalski/project-hub/releases/tag/v1.1.0
[1.3.0]: https://github.com/markus-michalski/project-hub/releases/tag/v1.3.0
[1.3.1]: https://github.com/markus-michalski/project-hub/releases/tag/v1.3.1
[1.3.2]: https://github.com/markus-michalski/project-hub/releases/tag/v1.3.2
[1.4.0]: https://github.com/markus-michalski/project-hub/releases/tag/v1.4.0
[1.5.0]: https://github.com/markus-michalski/project-hub/releases/tag/v1.5.0
[1.5.1]: https://github.com/markus-michalski/project-hub/releases/tag/v1.5.1
[2.1.0]: https://github.com/markus-michalski/project-hub/releases/tag/v2.1.0
[2.2.0]: https://github.com/markus-michalski/project-hub/releases/tag/v2.2.0
[2.2.1]: https://github.com/markus-michalski/project-hub/releases/tag/v2.2.1
[2.2.2]: https://github.com/markus-michalski/project-hub/releases/tag/v2.2.2
[2.3.0]: https://github.com/markus-michalski/project-hub/releases/tag/v2.3.0
[2.3.1]: https://github.com/markus-michalski/project-hub/releases/tag/v2.3.1
[2.4.0]: https://github.com/markus-michalski/project-hub/releases/tag/v2.4.0
[2.4.1]: https://github.com/markus-michalski/project-hub/releases/tag/v2.4.1
[2.5.0]: https://github.com/markus-michalski/project-hub/releases/tag/v2.5.0
[2.5.1]: https://github.com/markus-michalski/project-hub/releases/tag/v2.5.1
[2.6.0]: https://github.com/markus-michalski/project-hub/releases/tag/v2.6.0
[2.6.1]: https://github.com/markus-michalski/project-hub/releases/tag/v2.6.1
[2.7.0]: https://github.com/markus-michalski/project-hub/releases/tag/v2.7.0
[2.7.1]: https://github.com/markus-michalski/project-hub/releases/tag/v2.7.1

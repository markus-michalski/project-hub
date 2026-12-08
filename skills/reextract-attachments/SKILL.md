---
name: reextract-attachments
description: |
  Re-extract text from attachments that were stored before the clean extraction
  (#148/#149) — regenerates raw-dump/stale text siblings and fills in reading status and
  content hash, so old mails and documents become searchable.
  Use when: user says "Anhänge neu extrahieren", "alte Anhänge aufbereiten", "reextract",
  "Index für alte Anhänge auffüllen", "Rohdump durch Klartext ersetzen", or after an
  upgrade when existing projects still carry pre-#148 attachment data.
model: claude-sonnet-4-6
user-invocable: true
argument-hint: "[project-name]"
---

# Re-extract attachments

Bring attachments that predate the clean extraction (#148/#149) up to date: replace raw
MIME dumps and stale conversions with clean text, record each attachment's reading status
and content hash, and refresh the full-text index so the text becomes searchable.
Attachments whose extraction failed earlier are retried too. When OCR is enabled (config
`ocr_images`, project-hub#167), image attachments that were stored before OCR was turned on
are OCR'd here as well, so their machine-read text becomes searchable (`.svg`/`.heic` stay
unread).

Originals are never touched. A `<name>.md` slot that is itself a real attachment (for
example `x.pdf.md` sitting next to `x.pdf`), or that holds a file the plugin did not
generate, is never overwritten.

## Workflow

### 1. Determine scope

- An argument naming a project → resolve it with MCP `tool_get_project(<name>)` and use its
  `id` as `project_id`.
- No argument → ask: "Nur ein bestimmtes Projekt aufbereiten oder alle?" Use `project_id=0`
  for all projects, or the resolved project id for one.

### 2. Dry run first (mandatory)

Call MCP `tool_reextract_attachments(dry_run=True, project_id=<id or 0>)`.

Present the result as three groups, counts first:
- **Wird neu extrahiert** (`regenerated`): note id + attachment name.
- **Übersprungen** (`skipped`): name + reason (the `.md` slot is a real attachment or holds
  a file the plugin did not generate).
- **Fehlgeschlagen** (`failed`): name + error (usually: original file missing, or no stored
  path).

If `regenerated` is empty, report that nothing is pending and stop — do not apply.

### 3. Confirm, then apply

Ask the user to confirm before applying — regenerated siblings overwrite the current ones
(the originals stay untouched, so a regeneration can always be re-run later).

On confirmation, call MCP `tool_reextract_attachments(dry_run=False, project_id=<same id>)`
and report the final counts (regenerated / skipped / failed), naming any `failed` entries
so the user can check the missing originals.

### 4. Note

The index refresh happens automatically inside the tool. A second run changes no stored
data: settled attachments are left alone, and one whose extraction keeps failing is just
reported again (it is retried, e.g. after the converter is installed).

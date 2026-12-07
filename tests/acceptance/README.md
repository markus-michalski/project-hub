# Retrieval acceptance harness

Whether the extraction and indexing work (project-hub#156) actually fixed the original
problem — answers missing content that sits in older notes or attachments — is measured
here, not asserted. The harness runs a list of questions with known answers against the
search layer and reports how often the expected source is among the top-N hits, for the
current checkout and the pre-epic baseline, side by side.

## What it measures

- **Retrieval hit rate.** For each question: is the `expected_source` (a note title or an
  attachment file name) among the top-N search hits? The headline number is the fraction of
  questions whose source is found.
- **Baseline vs. current.** The same questions run against the last release before the epic
  (a separate checkout of the tag) and against the current checkout, so the improvement is
  visible as two numbers.
- **Coverage (project-hub#154).** The run prints the project's coverage line: how many notes
  are searched and by which engine, how many attachments carry readable text, how many could
  not be read.

It does **not** grade answer wording, and retrieval hit rate does not prove the model reasons
correctly over the hits — that is what the manual Claude-level check below is for.

## Question file format

A JSON array. Each entry:

```json
{
  "question": "Which brand colour was decided?",
  "query": "brand colour",
  "expected_source": "design-decision.eml",
  "expected_phrase": "violet"
}
```

- `question` — the natural-language question, used for the manual Claude check.
- `query` — the string fed to the search layer (optional; defaults to `question`).
- `expected_source` — the note title or attachment file name that holds the answer.
- `expected_phrase` — a phrase that should appear in the matched hit (optional, extra
  evidence; the headline metric is source-in-top-N). It is looked for in the hit's full
  text — for an attachment, the whole extracted attachment, not only the search snippet.

**The real question file lives outside the repository and is never committed** — it contains
questions about real client projects. The runner refuses a `--questions` path that resolves
inside the repo. Keep it somewhere like `~/.project-hub/acceptance-questions.json`.

The synthetic fixture (`fixture_questions.json`) is the one committed question set; it holds
no real data and is loaded only through `--fixture`, not `--questions`.

## Running it

The harness's own unit tests run with the normal suite (`pytest`, or
`pytest tests/acceptance/` alone). The commands below are the measurement itself.

Everything in fixture mode runs in a throwaway `HOME` that is removed afterwards, so the
fixture never touches your real database. Fixture mode needs SQLite with FTS5 and the
trigram tokenizer (SQLite 3.34 or later); without it the runner stops with an error
instead of reporting a false regression.

**Fixture (what CI runs):** build the synthetic project and compare against the baseline tag.

```bash
git worktree add ../baseline v2.7.1
python tests/acceptance/run_acceptance.py --fixture --baseline-path ../baseline
```

The fixture run exits non-zero if the current hit rate drops below 100% — a regression gate.

**Real project (maintainer, local):** read-only against your real database. Pick the project
id from `tool_list_projects` / `/resume`.

```bash
git worktree add ../baseline v2.7.1
python tests/acceptance/run_acceptance.py \
    --questions ~/.project-hub/acceptance-questions.json \
    --project-id <id> \
    --baseline-path ../baseline
```

The search path only reads, but run it on a machine whose database you are comfortable
opening; if in doubt, run against a copy by pointing `--home` at a directory that holds a
copied `.project-hub/project-hub.db`.

Options: `--top-n N` (default 5), `--fail-under FRACTION` (override the gate).

## Manual Claude-level check

The numbers above measure retrieval, not understanding. Once a run looks good, ask the same
questions through Claude in a normal `/resume` + `/search` session on the project and record,
per question, whether the answer **cited the right source** (the note or attachment the
question expects) or wrongly claimed nothing was found. A retrieval hit with a wrong or
absent citation is still a failure worth noting.

Record the result as a short table — question, retrieval hit (yes/no), Claude cited the right
source (yes/no) — and keep it with the run summary. Do not paste real project content into
the record; the question text and yes/no columns are enough.

## Acceptance sign-off (project-hub#155)

The epic is signed off when the maintainer has run the harness once against a real project and
summarised the result in epic #156 — baseline vs. current hit rate and the manual-check
outcome — **without any real project content**, only the numbers and yes/no columns.

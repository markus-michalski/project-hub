"""Baseline measurement for the acceptance harness (project-hub#155).

The honest "before" is the real pre-epic code, not a reimplementation. The baseline tag is
checked out into a separate working tree (``git worktree add``); this module runs that
checkout's ``tools.search.search_notes`` in a subprocess with ``PYTHONPATH`` pointed at its
server directory and ``HOME`` pointed at the same throwaway directory that holds the fixture
database. The baseline code therefore reads the identical fixture through its own, older
search — no knowledge of the harness required on the baseline side.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

from acc_questions import Question
from acc_runner import MeasureResult, evaluate

# Runs inside the baseline checkout's interpreter context (PYTHONPATH = its server dir).
# Reads {"queries": [...], "project_id": N} from stdin, prints a JSON list of result lists.
_DRIVER = r"""
import json, sys
from tools.search import search_notes

payload = json.loads(sys.stdin.read())
project_id = payload["project_id"]
out = []
for query in payload["queries"]:
    rows = search_notes(query, project_id)
    out.append([dict(row) for row in rows])
sys.stdout.write(json.dumps(out))
"""


def measure_baseline(
    server_dir: str,
    home: str,
    questions: list[Question],
    project_id: int,
    top_n: int,
) -> MeasureResult:
    """Measure retrieval with the baseline checkout's search over the fixture database.

    ``server_dir`` is the baseline checkout's ``servers/project-hub-server`` directory;
    ``home`` is the throwaway HOME holding the fixture DB. Raises ``RuntimeError`` if the
    subprocess fails.
    """
    env = dict(os.environ)
    env["HOME"] = home
    env["USERPROFILE"] = home
    env["PYTHONPATH"] = server_dir

    payload = json.dumps({"queries": [q.query for q in questions], "project_id": project_id})
    proc = subprocess.run(
        [sys.executable, "-c", _DRIVER],
        input=payload,
        env=env,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"baseline search subprocess failed (exit {proc.returncode}):\n{proc.stderr.strip()}"
        )

    try:
        per_query = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"baseline search subprocess output is not valid JSON ({exc}); "
            f"stdout: {proc.stdout[:500]!r}; stderr: {proc.stderr.strip()[:500]!r}"
        ) from exc
    outcomes = [evaluate(results, question, top_n) for question, results in zip(questions, per_query)]
    return MeasureResult(outcomes=outcomes)

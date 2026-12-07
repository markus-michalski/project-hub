#!/usr/bin/env python3
"""Retrieval acceptance runner for project-hub (project-hub#155).

Measures how often the expected source for a question is among a search's top-N hits, for
the current checkout and — when a baseline checkout is given — the pre-epic baseline, side by
side, plus the #154 coverage numbers. See ``tests/acceptance/README.md`` for the full
procedure, including the manual Claude-level check.

Two modes:

  --fixture                  Build the synthetic fixture project in a throwaway HOME and run
                             its committed question set. Used in CI; never touches real data.
  --questions <path>         Run an external question file (questions with known answers)
                             against an existing database. The path must be OUTSIDE the repo.

Examples:

  # CI: fixture, with a baseline checkout of the tag, must stay at 100%
  git worktree add ../baseline v2.7.1
  python tests/acceptance/run_acceptance.py --fixture --baseline-path ../baseline

  # Real project (maintainer, local): read-only against your real database
  python tests/acceptance/run_acceptance.py \\
      --questions ~/.project-hub/acceptance-questions.json --project-id 7 \\
      --baseline-path ../baseline
"""
from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CURRENT_SERVER_DIR = REPO_ROOT / "servers" / "project-hub-server"


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Retrieval acceptance runner (project-hub#155)")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--fixture", action="store_true", help="use the synthetic fixture project")
    source.add_argument("--questions", metavar="PATH", help="external question file (outside the repo)")
    parser.add_argument("--project-id", type=int, help="project to search (required with --questions)")
    parser.add_argument("--baseline-path", metavar="DIR", help="checkout of the baseline tag (e.g. v2.7.1)")
    parser.add_argument("--home", metavar="DIR", help="HOME to use in --questions mode (holds .project-hub/)")
    parser.add_argument("--top-n", type=int, default=5, help="rank cut for a hit (default 5)")
    parser.add_argument(
        "--fail-under",
        type=float,
        default=None,
        help="exit non-zero if the current hit rate falls below this fraction "
        "(default 1.0 for --fixture, 0.0 for --questions)",
    )
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    args = _parse_args(argv)
    if args.questions and args.project_id is None:
        print("error: --project-id is required with --questions", file=sys.stderr)
        return 2

    # Pick HOME: fixture always gets a throwaway one; --questions uses --home or the real HOME.
    if args.fixture:
        home = tempfile.mkdtemp(prefix="ph-acceptance-")
    else:
        home = str(Path(args.home).expanduser()) if args.home else str(Path.home())

    # tools.* must be importable before use_home_env touches tools.config.
    sys.path.insert(0, str(CURRENT_SERVER_DIR))
    import acc_baseline
    import acc_fixture
    import acc_questions
    import acc_runner

    acc_runner.use_home_env(home)

    if args.fixture:
        from tools.db import init_db

        init_db()
        info = acc_fixture.build_fixture()
        project_id = info.project_id
        questions = acc_fixture.fixture_questions()
        fail_under = 1.0 if args.fail_under is None else args.fail_under
    else:
        try:
            questions = acc_questions.load_questions(args.questions, REPO_ROOT)
        except (ValueError, FileNotFoundError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        project_id = args.project_id
        fail_under = 0.0 if args.fail_under is None else args.fail_under

    from tools.coverage import project_coverage
    from tools.search import search_notes

    current = acc_runner.measure(search_notes, questions, project_id, args.top_n)

    baseline = None
    if args.baseline_path:
        baseline_server = Path(args.baseline_path).expanduser().resolve() / "servers" / "project-hub-server"
        if not baseline_server.is_dir():
            print(f"error: no server dir at baseline path: {baseline_server}", file=sys.stderr)
            return 2
        baseline = acc_baseline.measure_baseline(str(baseline_server), home, questions, project_id, args.top_n)

    coverage = project_coverage(project_id)
    coverage_line = coverage.get("line", "") if "error" not in coverage else f"Coverage: {coverage['error']}"

    print(acc_runner.format_report(current, baseline, coverage_line, args.top_n))

    rate = current.hits / current.total if current.total else 0.0
    if rate < fail_under:
        print(f"\nFAIL: current hit rate {rate:.0%} is below the required {fail_under:.0%}.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

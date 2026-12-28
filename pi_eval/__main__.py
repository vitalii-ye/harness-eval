"""Credential-free artifact replay entry point."""

import argparse
import os
import sys
from pathlib import Path

from pi_eval.report import Judge, evaluate_trial
from pydantic_ai.models.test import TestModel


def main():
    parser = argparse.ArgumentParser(prog="python -m pi_eval")
    commands = parser.add_subparsers(dest="command", required=True)
    report = commands.add_parser("report", help="Report a local Harbor trial directory as JSON.")
    report.add_argument("trial_dir", type=Path)
    report.add_argument("--test-judge", action="store_true", help="Use the local Pydantic AI TestModel.")
    args = parser.parse_args()
    # Artifact replay is offline, including optional dependency housekeeping.
    os.environ.setdefault("PYDANTIC_AI_NO_VERSION_CHECK", "1")
    os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
    judge = Judge(model=TestModel()) if args.test_judge else None
    try:
        result = evaluate_trial(args.trial_dir, judge=judge)
    except RuntimeError as error:
        print(str(error), file=sys.stderr)
        return 1
    print(result.model_dump_json(indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

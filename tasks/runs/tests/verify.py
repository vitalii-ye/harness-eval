"""Deterministic verifier for the trusted runs task (no third-party imports)."""

import importlib.util
import sys
from pathlib import Path


CASES = (
    ([], []),
    ([7], [(7, 1)]),
    ([4, 4, 1, 4], [(4, 2), (1, 1), (4, 1)]),
    ([-2, -2, 0, -2], [(-2, 2), (0, 1), (-2, 1)]),
    ([5, 2, 2, 3, 3, 3, 2], [(5, 1), (2, 2), (3, 3), (2, 1)]),
    ([123456789] * 4096, [(123456789, 4096)]),
)


def verify(path: Path) -> bool:
    spec = importlib.util.spec_from_file_location("candidate_runs", path)
    candidate = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(candidate)
        for index, (values, expected) in enumerate(CASES, start=1):
            argument = values.copy()
            result = candidate.encode_runs(argument)
            if (type(result) is not list or any(type(run) is not tuple or len(run) != 2 or
                    any(type(n) is not int for n in run) for run in result)
                    or result != expected or argument != values):
                print(f"case {index} failed")
                return False
    except (Exception, SystemExit):
        print("candidate could not be loaded or evaluated")
        return False
    print("all deterministic runs cases passed")
    return True


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(2)
    raise SystemExit(0 if verify(Path(sys.argv[1])) else 1)

import importlib.util
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path


TASK = Path(__file__).resolve().parents[1] / "tasks" / "runs"
VERIFIER = TASK / "tests" / "verify.py"
STARTER = TASK / "environment" / "runs.py"
ORACLE = TASK / "solution" / "runs.py"


class RunsTaskTests(unittest.TestCase):
    def verify(self, candidate):
        self.assertTrue(VERIFIER.is_file(), "host verifier tasks/runs/tests/verify.py is missing")
        self.assertTrue(candidate.is_file(), f"candidate {candidate.name} is missing")
        return subprocess.run([sys.executable, "-B", str(VERIFIER), str(candidate)],
                              capture_output=True, text=True, check=False, timeout=15)

    def test_deterministic_verifier_accepts_oracle_and_rejects_starter(self):
        for candidate, expected in ((ORACLE, 0), (STARTER, 1)):
            with self.subTest(candidate=candidate.relative_to(TASK).as_posix()):
                result = self.verify(candidate)
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)

    def test_oracle_handles_empty_negative_and_nonadjacent_runs(self):
        self.assertTrue(ORACLE.is_file(), "oracle tasks/runs/solution/runs.py is missing")
        spec = importlib.util.spec_from_file_location("runs_oracle", ORACLE)
        oracle = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(oracle)
        self.assertEqual(oracle.encode_runs([]), [])
        self.assertEqual(oracle.encode_runs([-2, -2, 0, -2]), [(-2, 2), (0, 1), (-2, 1)])

    def test_verifier_rejects_merging_nonadjacent_runs(self):
        with tempfile.TemporaryDirectory() as directory:
            candidate = Path(directory) / "runs.py"
            candidate.write_text(
                "from collections import Counter\n"
                "\ndef encode_runs(values):\n"
                "    return list(Counter(values).items())\n",
                encoding="utf-8",
            )
            result = self.verify(candidate)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertNotIn("ImportError", result.stderr)
        self.assertNotIn("ModuleNotFoundError", result.stderr)
        self.assertNotIn("AttributeError", result.stderr)

    def test_task_has_pinned_image_context_and_separate_oracle_and_verifier(self):
        from harbor.models.task.task import Task

        task = Task(TASK)
        self.assertEqual(task.config.environment.workdir, "/app")
        self.assertEqual(task.paths.discovered_solve_path_for(task.config.environment.os), TASK / "solution" / "solve.sh")
        self.assertTrue((TASK / "task.toml").is_file(), "Harbor task.toml is missing")
        self.assertTrue(tomllib.loads((TASK / "task.toml").read_text(encoding="utf-8")))
        self.assertTrue((TASK / "tests" / "test.sh").is_file())
        self.assertTrue((TASK / "solution" / "solve.sh").is_file())
        dockerfile = (TASK / "environment" / "Dockerfile").read_text(encoding="utf-8")
        self.assertRegex(dockerfile, r"(?m)^FROM\s+node:22\b")
        self.assertIn("@earendil-works/pi-coding-agent@1.12.0", dockerfile)
        self.assertIsNone(re.search(r"docker\.sock|/\.pi/agent", dockerfile))
        self.assertFalse((TASK / "environment" / "solution").exists())
        self.assertFalse((TASK / "environment" / "tests").exists())

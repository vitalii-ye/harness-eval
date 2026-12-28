import json
import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


GOOD_TRIAL = Path(__file__).parent / "fixtures" / "good-trial"


class ReportingTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.trial = shutil.copytree(GOOD_TRIAL, Path(directory.name) / "trial")

    def report(self, **kwargs):
        from pi_eval.report import evaluate_trial

        return evaluate_trial(self.trial, **kwargs).model_dump(mode="json")

    def replace_fields(self, path, **changes):
        artifact = self.trial / path
        payload = json.loads(artifact.read_text(encoding="utf-8"))
        artifact.write_text(json.dumps({**payload, **changes}), encoding="utf-8")

    def test_completed_agent_requires_a_successful_exit(self):
        for code in (9, None):
            with self.subTest(code=code):
                self.replace_fields("agent/pi-run.json", returncode=code)
                report = self.report()
                self.assertEqual(report["agent_status"], "invalid")
                self.assertEqual(report["reward_status"], "measured")
                self.assertEqual(report["reward"], 1)

    def test_invalid_timing_is_not_finished_and_does_not_discard_reward(self):
        for finished_at in ("bad", 1_767_225_602, "1767225602", "2025-12-31T23:59:59Z"):
            with self.subTest(finished_at=finished_at):
                self.replace_fields("result.json", finished_at=finished_at)
                report = self.report()
                self.assertEqual(report["trial_status"], "unknown")
                self.assertEqual(report["result_status"], "invalid")
                self.assertIsNone(report["duration_seconds"])
                self.assertEqual(report["reward_status"], "measured")
                self.assertEqual(report["reward"], 1)

    def test_invalid_reward_valid_flag_cannot_label_reward_measured(self):
        for flag in ("false", 1, None):
            with self.subTest(flag=flag):
                self.replace_fields("result.json", reward_valid=flag)
                report = self.report()
                self.assertEqual(report["reward_status"], "invalid")
                self.assertIsNone(report["reward"])
                self.assertEqual(report["trial_status"], "finished")

    def test_invalid_trajectory_measurements_do_not_discard_reward(self):
        for metrics in ({"total_prompt_tokens": -1}, {"total_prompt_tokens": "42"},
                        {"total_completion_tokens": True}, {"total_cost_usd": 1e999}):
            with self.subTest(metrics=metrics):
                self.replace_fields("agent/trajectory.json", final_metrics=metrics)
                report = self.report()
                self.assertEqual(report["trajectory_status"], "invalid")
                self.assertIsNone(report["input_tokens"])
                self.assertIsNone(report["cost_usd"])
                self.assertEqual(report["reward_status"], "measured")
                self.assertEqual(report["reward"], 1)

    def test_negative_step_usage_invalidates_trajectory_even_with_valid_totals(self):
        path = "agent/trajectory.json"
        steps = json.loads((self.trial / path).read_text(encoding="utf-8"))["steps"]
        steps[1]["metrics"] = {"prompt_tokens": -1}
        self.replace_fields(path, steps=steps)
        report = self.report()
        self.assertEqual(report["trajectory_status"], "invalid")
        self.assertIsNone(report["input_tokens"])
        self.assertEqual(report["reward"], 1)

    def test_replay_is_deterministic_and_preserves_measurements(self):
        result = self.report()
        self.assertEqual(result, self.report())
        for key, expected in {
            "reward": 1.0,
            "agent_status": "completed",
            "trajectory_status": "valid",
            "tool_calls": 1,
            "input_tokens": 42,
            "output_tokens": None,
            "judge": None,
        }.items():
            with self.subTest(field=key):
                self.assertEqual(result[key], expected)

    def test_reward_stays_authoritative_when_trajectory_is_invalid(self):
        (self.trial / "result.json").write_text(
            '{"verifier_result":{"rewards":{"reward":0}}}', encoding="utf-8"
        )
        (self.trial / "agent" / "trajectory.json").write_text("{broken", encoding="utf-8")
        result = self.report()
        self.assertEqual(result["reward"], 0)
        self.assertIsNotNone(result["reward"])
        self.assertEqual(result["agent_status"], "completed")
        self.assertEqual(result["trajectory_status"], "invalid")
        self.assertIsNone(result["tool_calls"])
        self.assertIsNone(result["input_tokens"])

    def test_missing_and_malformed_reward_are_unknown(self):
        result_file = self.trial / "result.json"
        result_file.unlink()
        self.assertIsNone(self.report()["reward"])
        result_file.write_text("not json", encoding="utf-8")
        self.assertIsNone(self.report()["reward"])
        result_file.write_text(json.dumps({"verifier_result": {"rewards": {"reward": "bad"}}}),
                               encoding="utf-8")
        self.assertIsNone(self.report()["reward"])

    def test_harbor_exception_and_excluded_reward_are_reported_separately(self):
        (self.trial / "result.json").write_text(json.dumps({
            "verifier_result": {"rewards": {"reward": 0}}, "reward_valid": False,
            "exception_info": {"exception_message": "SENTINEL_EXCEPTION"},
            "agent_execution": {"started_at": "2026-01-01T00:00:01Z",
                                "finished_at": "2026-01-01T00:00:02Z"},
        }), encoding="utf-8")
        report = self.report()
        self.assertEqual(report["reward"], 0)
        self.assertEqual(report["reward_status"], "excluded")
        self.assertEqual(report["trial_status"], "exception")
        self.assertEqual(report["agent_duration_seconds"], 1.0)
        self.assertNotIn("SENTINEL_", json.dumps(report))

    def test_typed_test_model_judgment_cannot_supply_or_replace_reward(self):
        from pi_eval.report import Judge

        from pydantic_ai import models
        from pydantic_ai.models.test import TestModel

        result_file = self.trial / "result.json"
        result_file.write_text('{"verifier_result":{"rewards":{"reward":0}}}', encoding="utf-8")
        with patch.object(models, "ALLOW_MODEL_REQUESTS", False):
            judged = self.report(judge=Judge(model=TestModel()))
            result_file.unlink()
            without_reward = self.report(judge=Judge(model=TestModel()))
        self.assertEqual(judged["reward"], 0)
        self.assertIsNone(without_reward["reward"])
        self.assertIsInstance(judged["judge"]["verdict"], str)
        self.assertIsInstance(judged["judge"]["rationale"], str)
        self.assertIsNotNone(without_reward["judge"])

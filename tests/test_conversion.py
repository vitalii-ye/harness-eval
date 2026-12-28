import json
import os
import subprocess
import sys
import unittest
from pathlib import Path


FIXTURE = Path(__file__).parent / "fixtures" / "pi-completed.jsonl"
PI_VERSION = "1.12.0"
MODEL = "openai/fixture-model"
RAW_ERROR = "SENTINEL_PRIVATE_PROVIDER_ERROR"


def convert(lines, *, returncode=0):
    from pi_eval.agent import convert as convert_pi

    return convert_pi(lines, pi_version=PI_VERSION, model=MODEL, returncode=returncode)


def fixture_lines():
    return FIXTURE.read_text(encoding="utf-8").splitlines()


def assistant_end(stop_reason):
    return json.dumps({
        "type": "message_end",
        "message": {
            "role": "assistant",
            "content": [],
            "stopReason": stop_reason,
            "errorMessage": RAW_ERROR,
            "timestamp": 1767225600004,
        },
    })


class ConversionTests(unittest.TestCase):
    def test_real_atif_keeps_visible_tool_correlation_and_measured_usage(self):
        result = convert(fixture_lines())
        self.assertEqual(result.status, "completed")

        from harbor.models.trajectories.trajectory import Trajectory

        self.assertIsInstance(result.trajectory, Trajectory)
        raw = result.trajectory.model_dump_json(exclude_none=True)
        self.assertNotIn("SENTINEL_", raw)
        atif = Trajectory.model_validate_json(raw).model_dump(mode="json")
        self.assertEqual(atif["schema_version"], "ATIF-v1.7")
        self.assertEqual(atif["session_id"], "f8d75f5f-c1af-451d-9610-f2d86bc75ce7")
        self.assertEqual(atif["agent"]["version"], PI_VERSION)
        self.assertEqual(atif["agent"]["model_name"], MODEL)
        self.assertIn("Inspection complete.", raw)

        calls = [call for step in atif["steps"] for call in step.get("tool_calls") or []]
        observations = [item for step in atif["steps"]
                        for item in (step.get("observation") or {}).get("results", [])]
        self.assertEqual([(call["tool_call_id"], call["function_name"], call["arguments"])
                          for call in calls], [("call_1", "read", {"path": "runs.py"})])
        self.assertEqual([item["source_call_id"] for item in observations], ["call_1"])
        self.assertIn("Visible tool output.", json.dumps(observations))
        self.assertEqual(atif["final_metrics"]["total_prompt_tokens"], 42)
        self.assertEqual(atif["final_metrics"]["total_completion_tokens"], 0)

    def test_reported_tool_and_compaction_usage_survives_task_side_projection(self):
        from pi_eval import wire

        lines = fixture_lines()
        tool = json.loads(lines[4])
        tool["message"]["usage"] = {"input": 10, "output": 3, "cacheRead": 2, "cacheWrite": 1,
                                    "cost": {"total": 0.125}}
        compact = json.dumps({"type": "compaction_end", "reason": "threshold", "aborted": False,
                              "willRetry": False, "result": {
                                  "summary": "SENTINEL_COMPACTION_SUMMARY", "tokensBefore": 100,
                                  "estimatedTokensAfter": 10, "firstKeptEntryId": "SENTINEL_ENTRY_ID",
                                  "details": {"note": "SENTINEL_COMPACTION_DETAILS"},
                                  "usage": {"input": 5, "output": 4, "cacheRead": 1,
                                            "cost": {"total": 0.25}},
                              }})
        # A duplicate finalized tool snapshot and the cumulative agent_end
        # snapshot must not become additional observations.
        raw = [*lines[:4], json.dumps(tool), json.dumps(tool), *lines[5:-1], compact, lines[-1]]
        projected = subprocess.run(
            [sys.executable, "-c", Path(wire.__file__).read_text(encoding="utf-8"), "PI_TEST_AUTH"],
            input="\n".join(raw), capture_output=True, text=True, timeout=15, check=True,
        ).stdout
        self.assertNotIn("SENTINEL_", projected)
        for stream in (raw, projected.splitlines()):
            with self.subTest(task_side_projection=stream is not raw):
                result = convert(stream)
                self.assertEqual(result.status, "completed")
                atif = result.trajectory
                self.assertEqual(len(atif.steps), 3)
                self.assertEqual(atif.steps[1].metrics.prompt_tokens, 55)
                self.assertEqual(atif.steps[1].metrics.completion_tokens, 3)
                self.assertEqual(atif.final_metrics.total_prompt_tokens, 61)
                self.assertEqual(atif.final_metrics.total_completion_tokens, 7)
                self.assertEqual(atif.final_metrics.total_cached_tokens, 3)
                self.assertEqual(atif.final_metrics.total_cost_usd, 0.375)
                self.assertNotIn("SENTINEL_", atif.model_dump_json())

    def test_compaction_usage_zero_and_missing_stay_distinct(self):
        lines = fixture_lines()
        final = json.loads(lines[5])
        final["message"].pop("usage")
        for data, expected in (({}, None), ({"result": {"usage": {"output": 0}}}, 0)):
            with self.subTest(data=data):
                compact = json.dumps({"type": "compaction_end", **data})
                result = convert([*lines[:5], json.dumps(final), *lines[6:-1], compact, lines[-1]])
                self.assertEqual(result.status, "completed")
                self.assertEqual(result.trajectory.final_metrics.total_completion_tokens, expected)

    def test_malformed_nested_usage_cannot_complete(self):
        from pi_eval.wire import filter_stream

        lines = fixture_lines()
        tool = json.loads(lines[4])
        tool["message"]["usage"] = {"input": -1}
        compact = json.dumps({"type": "compaction_end", "result": {"usage": {"output": False}}})
        cases = ([*lines[:4], json.dumps(tool), *lines[5:]], [*lines[:-1], compact, lines[-1]])
        for case in cases:
            with self.subTest(case=case):
                self.assertEqual(convert(case).status, "malformed")
                self.assertEqual(convert(filter_stream(case)).status, "malformed")

    def test_parallel_tool_results_may_arrive_in_either_order_before_next_assistant(self):
        lines = fixture_lines()
        first = json.loads(lines[3])
        first["message"]["content"].append({"type": "toolCall", "id": "call_2", "name": "read", "arguments": {}})
        second_result = json.loads(lines[4])
        second_result["message"]["toolCallId"] = "call_2"
        lines[3] = json.dumps(first)
        results = (lines[4], json.dumps(second_result))
        for batch in (results, results[::-1]):
            with self.subTest(batch=batch):
                result = convert([*lines[:4], *batch, *lines[5:]])
                self.assertEqual(result.status, "completed")
                self.assertEqual({item.source_call_id for item in result.trajectory.steps[1].observation.results},
                                 {"call_1", "call_2"})

    def test_missing_usage_is_not_reported_as_zero(self):
        events = [json.loads(line) for line in fixture_lines()]
        del events[5]["message"]["usage"]
        result = convert(map(json.dumps, events))
        self.assertEqual(result.status, "completed")
        self.assertIsNone(result.trajectory.final_metrics.total_completion_tokens)

    def test_agent_end_before_retry_is_not_terminal(self):
        lines = fixture_lines()
        failed_final = [*lines[:5], assistant_end("error"), lines[-2]]
        self.assertNotEqual(convert(failed_final).status, "completed")
        recovered = convert([*failed_final, *lines[5:]])
        self.assertEqual(recovered.status, "completed")
        self.assertNotIn(RAW_ERROR, recovered.trajectory.model_dump_json())

    def test_exit_zero_error_abort_and_missing_settlement_are_not_success(self):
        lines = fixture_lines()
        for stop_reason, expected in (("error", "failed"), ("aborted", "aborted")):
            with self.subTest(stop_reason=stop_reason):
                result = convert([*lines[:5], assistant_end(stop_reason), *lines[6:]])
                self.assertEqual(result.status, expected)
                safe = result.trajectory.model_dump_json() if result.trajectory is not None else ""
                self.assertNotIn(RAW_ERROR, safe + str(result.diagnostics))
        self.assertEqual(convert(lines[:-1]).status, "incomplete")
        self.assertEqual(convert(lines, returncode=7).status, "failed")

    def test_settlement_abort_and_missing_tool_result_cannot_complete(self):
        lines = fixture_lines()
        aborted = convert([*lines[:-1], '{"type":"agent_settled","aborted":true}'])
        self.assertEqual(aborted.status, "aborted")
        self.assertEqual(convert(lines[:4] + lines[5:]).status, "incomplete")
        self.assertEqual(convert(lines[:3] + lines[4:]).status, "malformed")

    def test_task_side_filter_process_drops_private_content_before_transport(self):
        from pi_eval import wire

        result = subprocess.run(
            [sys.executable, "-c", Path(wire.__file__).read_text(encoding="utf-8"), "PI_TEST_AUTH"],
            input=FIXTURE.read_text(encoding="utf-8").replace("Visible tool output.", "SENTINEL_AUTH"),
            env={**os.environ, "PI_TEST_AUTH": "SENTINEL_AUTH"},
            capture_output=True, text=True, timeout=15, check=True,
        )
        self.assertNotIn("SENTINEL_", result.stdout + result.stderr)
        self.assertIn("[redacted]", result.stdout)
        self.assertEqual(convert(result.stdout.splitlines()).status, "completed")

    def test_malformed_message_end_is_not_silently_projected(self):
        from pi_eval.wire import filter_stream

        lines = fixture_lines()
        for field, value in (
            ("content", [{"type": "text", "text": 42}]),
            ("content", [{"type": "misspelled"}]),
            ("role", "misspelled"),
            ("usage", {"output": -1}),
        ):
            with self.subTest(field=field, value=value):
                final = json.loads(lines[5])
                final["message"][field] = value
                bad = [*lines[:5], json.dumps(final), *lines[6:]]
                self.assertEqual(convert(bad).status, "malformed")
                self.assertEqual(convert(filter_stream(bad)).status, "malformed")

        for message in ({}, {"role": "system"}):
            with self.subTest(message=message):
                bad = [*lines[:-1], json.dumps({"type": "message_end", "message": message}), lines[-1]]
                self.assertEqual(convert(filter_stream(bad)).status, "malformed")

    def test_valid_system_message_is_omitted(self):
        lines = fixture_lines()
        system = '{"type":"message_end","message":{"role":"system","content":"SENTINEL_SYSTEM"}}'
        result = convert([lines[0], '{"type":"agent_start"}', system, *lines[1:]])
        self.assertEqual(result.status, "completed")
        self.assertNotIn("SENTINEL_SYSTEM", result.trajectory.model_dump_json())

    def test_model_identity_is_required_on_successful_assistant_messages(self):
        lines = fixture_lines()
        for field, value in (("provider", "anthropic"), ("model", "different-model"), ("model", None)):
            with self.subTest(field=field, value=value):
                final = json.loads(lines[5])
                if value is None:
                    del final["message"][field]
                else:
                    final["message"][field] = value
                result = convert([*lines[:5], json.dumps(final), *lines[6:]])
                self.assertEqual(result.status, "malformed")
                self.assertIsNone(result.trajectory)

    def test_terminal_order_rejects_late_tool_results_and_events_after_settlement(self):
        lines = fixture_lines()
        for case, bad in {
            "late tool result": [*lines[:4], lines[5], lines[4], *lines[6:]],
            "assistant after settlement": [*lines[:-1], lines[-1], lines[5], lines[-1]],
            "restart after settlement": [*lines, '{"type":"agent_start"}', lines[5], lines[-1]],
        }.items():
            with self.subTest(case=case):
                self.assertEqual(convert(bad).status, "malformed")

    def test_malformed_input_does_not_fabricate_trajectory(self):
        result = convert(['{"type":"session", bad SENTINEL_MALFORMED'])
        self.assertEqual(result.status, "malformed")
        self.assertIsNone(result.trajectory)
        self.assertTrue(result.diagnostics)
        self.assertNotIn("SENTINEL_MALFORMED", str(result.diagnostics))

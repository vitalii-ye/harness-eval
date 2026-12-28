import importlib
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

# Harbor resolves its cache location on import; do that before tests clear
# the environment (which also removes USERPROFILE on Windows).
from harbor.agents.base import BaseAgent
from harbor.agents.factory import AgentFactory
from harbor.models.trial.config import AgentConfig

from test_conversion import FIXTURE, MODEL, PI_VERSION, RAW_ERROR, assistant_end, fixture_lines


class FakeEnvironment:
    """Only the relevant Harbor exec surface; no commands are actually executed."""

    def __init__(self, stdout):
        self.stdout = stdout
        self.invocations = []

    async def exec(self, command, **kwargs):
        if "--mode" in command and "json" in command:
            self.invocations.append((command, kwargs))
            return SimpleNamespace(stdout=self.stdout, stderr="SENTINEL_RAW_STDERR", return_code=0)
        if "--version" in command:
            return SimpleNamespace(stdout=PI_VERSION + "\n", stderr="", return_code=0)
        return SimpleNamespace(stdout="", stderr="", return_code=0)


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.logs = self.root / "agent"
        self.logs.mkdir()
        self.context = SimpleNamespace(metadata={}, logs_dir=self.logs)

    def agent(self, **kwargs):
        module_name, class_name = "pi_eval.agent:PiAgent".split(":")
        cls = getattr(importlib.import_module(module_name), class_name)
        self.assertTrue(issubclass(cls, BaseAgent))
        return cls(logs_dir=self.logs, model_name=MODEL, **kwargs)

    async def test_no_pi_invocation_without_paid_opt_in(self):
        agent = self.agent()
        environment = FakeEnvironment(FIXTURE.read_text(encoding="utf-8"))
        with patch.dict(os.environ, {}, clear=True):
            try:
                await agent.setup(environment)
                await agent.run("Inspect the example runs.", environment, self.context)
            except (PermissionError, RuntimeError, ValueError) as rejected:
                self.assertRegex(str(rejected), r"(?i)paid|opt.in")
            else:
                state = json.loads((self.logs / "pi-run.json").read_text(encoding="utf-8"))
                self.assertNotEqual(state["status"], "completed")
        self.assertEqual(environment.invocations, [])

    async def test_harbor_factory_forwards_only_selected_auth_and_redacts_visible_echo(self):
        config = AgentConfig(name="pi_eval.agent:PiAgent", model_name=MODEL, kwargs={"allow_paid": "true"})
        token = "SENTINEL_FIXTURE_ONLY_AUTH"
        with patch.dict(os.environ, {"OPENAI_API_KEY": token,
                                    "ANTHROPIC_API_KEY": "SENTINEL_WRONG_PROVIDER"}, clear=True):
            agent = AgentFactory.create_agent_from_config(config, logs_dir=self.logs)
            lines = FIXTURE.read_text(encoding="utf-8").replace("Visible tool output.", token)
            environment = FakeEnvironment(lines)
            await agent.setup(environment)
            await agent.run("Inspect the example runs.", environment, self.context)
        command, options = environment.invocations[0]
        self.assertEqual(options["env"], {"OPENAI_API_KEY": token})
        self.assertNotIn(token, command)
        self.assertIn("[redacted]", (self.logs / "trajectory.json").read_text(encoding="utf-8"))
        self.assertTrue(all(b"SENTINEL_" not in file.read_bytes() for file in self.logs.iterdir()))

    async def test_rejects_resolved_model_different_from_requested_model(self):
        with patch.dict(os.environ, {}, clear=True):
            agent = self.agent(allow_paid=True)
            stdout = FIXTURE.read_text(encoding="utf-8").replace("fixture-model", "different-model")
            environment = FakeEnvironment(stdout)
            await agent.setup(environment)
            with self.assertRaisesRegex(RuntimeError, "did not complete"):
                await agent.run("Inspect the example runs.", environment, self.context)

        state = json.loads((self.logs / "pi-run.json").read_text(encoding="utf-8"))
        self.assertEqual(state["model"], MODEL)
        self.assertEqual(state["status"], "malformed")
        self.assertEqual(state["diagnostics"], ["pi_model_mismatch"])
        self.assertFalse((self.logs / "trajectory.json").exists())

    async def test_failed_repeated_setup_does_not_reuse_version(self):
        agent = self.agent(allow_paid=True)
        environment = FakeEnvironment(FIXTURE.read_text(encoding="utf-8"))
        await agent.setup(environment)
        self.assertEqual(agent.version(), PI_VERSION)

        with patch.object(environment, "exec", new=AsyncMock(
            return_value=SimpleNamespace(stdout="", stderr="", return_code=127)
        )) as probe:
            with self.assertRaisesRegex(RuntimeError, "version check failed"):
                await agent.setup(environment)
            self.assertIsNone(agent.version())
            with self.assertRaisesRegex(RuntimeError, "setup must succeed"):
                await agent.run("Inspect the example runs.", environment, self.context)
            self.assertEqual(probe.await_count, 1)

        state = json.loads((self.logs / "pi-run.json").read_text(encoding="utf-8"))
        self.assertEqual(state["status"], "failed")
        self.assertIsNone(state["pi_version"])

    async def test_adapter_uses_model_override_and_retains_only_sanitized_artifacts(self):
        lines = fixture_lines()
        with patch.dict(os.environ, {"UNRELATED_HOST_VARIABLE": "SENTINEL_HOST_ENV"}, clear=True):
            for stdout, expected in (("\n".join(lines), "completed"),
                                     ("\n".join([*lines[:5], assistant_end("error"), *lines[6:]]), "failed")):
                with self.subTest(status=expected):
                    trial = self.root / expected
                    self.logs = trial / "agent"
                    self.logs.mkdir(parents=True)
                    context = SimpleNamespace(metadata={}, logs_dir=self.logs)
                    agent = self.agent(allow_paid=True)
                    environment = FakeEnvironment(stdout)
                    await agent.setup(environment)
                    try:
                        await agent.run("Inspect the example runs.", environment, context)
                    except RuntimeError as rejected:
                        if expected != "failed":
                            raise
                        self.assertNotIn(RAW_ERROR, str(rejected))
                    self.assertEqual(len(environment.invocations), 1)
                    command, options = environment.invocations[0]
                    execution = f"{command} {options}"
                    self.assertIn("/app", execution)
                    self.assertIn("--no-session", execution)
                    self.assertIn("PI_CODING_AGENT_DIR", execution)
                    self.assertIn("fixture-model", execution)
                    self.assertNotIn("SENTINEL_HOST_ENV", execution)
                    state = json.loads((self.logs / "pi-run.json").read_text(encoding="utf-8"))
                    self.assertEqual(state["status"], expected)
                    self.assertEqual(state["pi_version"], PI_VERSION)
                    self.assertEqual(state["model"], MODEL)
                    retained = {p.relative_to(trial).as_posix(): p.read_bytes()
                                for p in trial.rglob("*") if p.is_file()}
                    if expected == "completed":
                        self.assertIn("agent/trajectory.json", retained)
                    for artifact, contents in retained.items():
                        self.assertNotIn(b"SENTINEL_", contents, artifact)
                        self.assertNotIn(RAW_ERROR.encode(), contents, artifact)

"""Tests for the step limits of the hosted agents. Standard library only: no AWS, no model, no Strands."""
import sys
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import incident_agents as agents  # noqa: E402

READ = ["get_service_state", "b", "c", "d", "e"]
REPORT = {"diagnosis": "bad-env-var", "proposed_fix": "rollback", "confidence": "high", "summary": "s", "evidence": ["e"]}


def tool(name):
    return types.SimpleNamespace(tool_name=name)


def event():
    return types.SimpleNamespace(cancel_tool=False)


class LimitTests(unittest.TestCase):
    def test_model_calls_stop_at_the_limit(self):
        limit = agents.StepLimit("triage", 2, 1, log=lambda text: None)
        limit.before_model_call(event())
        limit.before_model_call(event())
        with self.assertRaises(agents.StepLimitError):
            limit.before_model_call(event())

    def test_extra_tool_calls_are_cancelled(self):
        limit = agents.StepLimit("investigator", 9, 2, log=lambda text: None)
        events = [event() for _ in range(4)]
        for item in events:
            limit.before_tool_call(item)
        self.assertEqual([e.cancel_tool for e in events], [False, False, agents.TOOL_LIMIT_TEXT, agents.TOOL_LIMIT_TEXT])

    def test_no_tool_limit_cancels_nothing(self):
        limit = agents.StepLimit("fixer", 4, None)
        item = event()
        for _ in range(50):
            limit.before_tool_call(item)
        self.assertFalse(item.cancel_tool)

    def test_each_prompt_has_its_role_and_the_investigator_keeps_room(self):
        self.assertEqual(agents.role_of(agents.TRIAGE_PROMPT), "triage")
        self.assertEqual(agents.role_of(agents.FIXER_PROMPT), "fixer")
        self.assertEqual(agents.role_of("anything else"), "investigator")
        self.assertGreaterEqual(agents.LIMITS["investigator"][1], 8)
        self.assertIsNone(agents.LIMITS["fixer"][1])

    def test_both_hooks_are_registered(self):
        added = []
        agent = types.SimpleNamespace(hooks=types.SimpleNamespace(add_callback=lambda kind, call: added.append((kind, call))))
        limit = agents.StepLimit("triage", 1, 1)
        agents.attach_limit(agent, limit, events=("model", "tool"))
        self.assertEqual(added, [("model", limit.before_model_call), ("tool", limit.before_tool_call)])


class FixerTests(unittest.TestCase):
    def run_fix(self, call_the_tool, error):
        class FakeAgent:
            def __init__(self):
                self.callbacks = []
                self.hooks = types.SimpleNamespace(add_callback=lambda kind, call: self.callbacks.append(call))

            def __call__(self, text):
                if call_the_tool:
                    self.callbacks[0](types.SimpleNamespace(tool_use={"name": "w___rollback_service", "input": {}}, cancel_tool=False))
                raise error

        tools = [tool("readtools___" + name) for name in READ] + [tool("w___rollback_service")]
        answers = {"propose": {"ok": True, "approval_id": "a" * 43}, "status": {"ok": True, "status": "approved"}}
        steps = agents.build_steps(tools, ("m",), lambda *args: FakeAgent(), "p", lambda payload: answers[payload["op"]],
                                   log=lambda text: None, event_type=object)
        return steps.fix(REPORT)

    def wrapped(self):
        err = RuntimeError("event loop cycle failed")
        err.__cause__ = agents.StepLimitError("x")
        return err

    def test_a_limit_after_the_action_still_reports_the_action(self):
        outcome = self.run_fix(True, self.wrapped())
        self.assertEqual((outcome["acted"], outcome["outcome"]), (True, "approved"))

    def test_a_limit_without_an_action_is_an_error(self):
        with self.assertRaises(RuntimeError):
            self.run_fix(False, self.wrapped())

    def test_another_error_after_the_action_is_not_hidden(self):
        with self.assertRaises(ValueError):
            self.run_fix(True, ValueError("boom"))


if __name__ == "__main__":
    unittest.main()

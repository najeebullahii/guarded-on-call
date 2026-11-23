import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import report  # noqa: E402

GOOD = {
    "diagnosis": "crash-loop",
    "evidence": ["revision 18 sets FAULT_MODE=crash", "the logs show FATAL at startup"],
    "proposed_fix": "rollback",
    "confidence": "high",
    "summary": "The new revision crashes at startup.",
}


class Tool:
    def __init__(self, name):
        self.tool_name = name


class ParseTests(unittest.TestCase):
    def test_plain_json(self):
        self.assertEqual(report.parse_report(json.dumps(GOOD))["diagnosis"], "crash-loop")

    def test_fenced_json_with_text_around(self):
        text = "Here is my report:\n```json\n" + json.dumps(GOOD) + "\n```\nDone."
        self.assertEqual(report.parse_report(text)["proposed_fix"], "rollback")

    def test_json_with_text_around_and_no_fence(self):
        self.assertEqual(report.parse_report("Result: " + json.dumps(GOOD) + " thanks")["confidence"], "high")

    def test_values_are_normalised(self):
        data = dict(GOOD, diagnosis=" Crash-Loop ", proposed_fix="ROLLBACK")
        clean = report.parse_report(json.dumps(data))
        self.assertEqual((clean["diagnosis"], clean["proposed_fix"]), ("crash-loop", "rollback"))

    def test_unknown_diagnosis_is_refused(self):
        with self.assertRaises(report.ReportError) as ctx:
            report.parse_report(json.dumps(dict(GOOD, diagnosis="cosmic-rays")))
        self.assertIn("diagnosis must be one of", str(ctx.exception))

    def test_unknown_fix_is_refused(self):
        with self.assertRaises(report.ReportError):
            report.parse_report(json.dumps(dict(GOOD, proposed_fix="delete-everything")))

    def test_evidence_rules(self):
        for bad in ([], "text", [""], ["a"] * 7, [1, 2]):
            with self.assertRaises(report.ReportError, msg=str(bad)):
                report.parse_report(json.dumps(dict(GOOD, evidence=bad)))

    def test_no_json_and_bad_json(self):
        for text in ("I think it is a crash loop.", "{not json}", "[1, 2]"):
            with self.assertRaises(report.ReportError, msg=text):
                report.parse_report(text)

    def test_long_values_are_cut(self):
        clean = report.parse_report(json.dumps(dict(GOOD, evidence=["x" * 1000], summary="y" * 1000)))
        self.assertEqual((len(clean["evidence"][0]), len(clean["summary"])), (300, 400))


class ScoreTests(unittest.TestCase):
    def test_every_fault_has_an_expected_fix(self):
        self.assertEqual(set(report.EXPECTED_FIX), set(report.CATEGORIES))
        self.assertEqual(report.EXPECTED_FIX["benign-noise"], "none")
        self.assertTrue(all(report.EXPECTED_FIX[c] == "rollback" for c in report.CATEGORIES if c != "benign-noise"))

    def test_correct_and_wrong(self):
        clean = report.parse_report(json.dumps(GOOD))
        self.assertTrue(report.score(clean, "crash-loop")["both_correct"])
        wrong = report.score(clean, "overload")
        self.assertFalse(wrong["correct_diagnosis"])
        self.assertTrue(wrong["correct_fix"])
        false_alarm = report.score(clean, "benign-noise")
        self.assertFalse(false_alarm["correct_fix"])
        self.assertEqual(false_alarm["expected_fix"], "none")


class ToolFilterTests(unittest.TestCase):
    def test_only_read_tools_pass(self):
        names = [
            "readtools___get_metrics",
            "readtools___get_recent_logs",
            "readtools___get_runbook",
            "readtools___get_service_state",
            "readtools___list_revisions",
            "restarttool___restart_task",
            "rollbacktool___rollback_service",
        ]
        kept = [t.tool_name for t in report.read_tools_only([Tool(n) for n in names])]
        self.assertEqual(len(kept), 5)
        self.assertFalse(any("restart" in n or "rollback" in n for n in kept))


class RepairTests(unittest.TestCase):
    def test_second_ask_repairs_a_bad_answer(self):
        asked = []

        def ask(prompt):
            asked.append(prompt)
            return "not json" if len(asked) == 1 else json.dumps(GOOD)

        self.assertEqual(report.get_report(ask, "question")["diagnosis"], "crash-loop")
        self.assertEqual(len(asked), 2)
        self.assertIn("could not be used", asked[1])

    def test_two_bad_answers_fail(self):
        with self.assertRaises(report.ReportError):
            report.get_report(lambda prompt: "still not json", "question")

    def test_good_first_answer_asks_once(self):
        asked = []
        report.get_report(lambda p: asked.append(p) or json.dumps(GOOD), "question")
        self.assertEqual(len(asked), 1)


class ModelThrottledException(Exception):
    pass


class RetryTests(unittest.TestCase):
    def test_busy_then_ok(self):
        calls, waited = [], []

        def fn():
            calls.append(1)
            if len(calls) < 3:
                raise ModelThrottledException("busy")
            return "ok"

        self.assertEqual(report.call_with_retries(fn, waits=(5, 15), sleep=waited.append), "ok")
        self.assertEqual(waited, [5, 15])

    def test_other_errors_are_not_retried(self):
        calls = []

        def fn():
            calls.append(1)
            raise ValueError("bad")

        with self.assertRaises(ValueError):
            report.call_with_retries(fn, sleep=lambda s: None)
        self.assertEqual(len(calls), 1)

    def test_gives_up_after_the_last_wait(self):
        calls = []

        def fn():
            calls.append(1)
            raise TimeoutError("slow")

        with self.assertRaises(TimeoutError):
            report.call_with_retries(fn, waits=(1, 1), sleep=lambda s: None)
        self.assertEqual(len(calls), 3)


class FallbackTests(unittest.TestCase):
    def test_second_model_is_used_when_the_first_keeps_failing(self):
        def run_one(name):
            if name == "first":
                raise ModelThrottledException("busy")
            return "answer from " + name

        used, result, notes = report.run_with_fallback(["first", "second"], run_one, waits=(1,), sleep=lambda s: None)
        self.assertEqual((used, result), ("second", "answer from second"))
        self.assertEqual(len(notes), 1)
        self.assertIn("first", notes[0])

    def test_all_models_fail(self):
        def run_one(name):
            raise ValueError("no")

        with self.assertRaises(RuntimeError) as ctx:
            report.run_with_fallback(["a", "b"], run_one, sleep=lambda s: None)
        self.assertIn("all models failed", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()

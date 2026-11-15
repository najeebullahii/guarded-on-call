"""Local tests for the write tools. They use fake AWS clients and need no AWS login."""
import contextlib
import io
import json
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

WRITE_DIR = Path(__file__).resolve().parents[1] / "write"
sys.path.insert(0, str(WRITE_DIR))
import common  # noqa: E402
import restart  # noqa: E402
import rollback  # noqa: E402

FAKE_ACCOUNT = "12345678" + "9012"  # obviously fake, built in two parts so scans for 12 digit numbers stay clean
DIGEST = "sha256:" + "ab" * 32
OTHER = "sha256:" + "cd" * 32
REG = f"{FAKE_ACCOUNT}.dkr.ecr.us-east-1.amazonaws.com/guarded-on-call-patient"


def context(tool):
    return SimpleNamespace(
        client_context=SimpleNamespace(custom={"bedrockAgentCoreToolName": f"writetools___{tool}"})
    )


def td_arn(n, family="guarded-on-call-patient"):
    return f"arn:aws:ecs:us-east-1:{FAKE_ACCOUNT}:task-definition/{family}:{n}"


class FakeEcs:
    """revisions: {number: (image, tags dict)}"""

    def __init__(self, current, revisions, desired=1):
        self.current, self.revisions, self.desired = current, revisions, desired
        self.updates = []

    def describe_services(self, **kw):
        return {"services": [{"taskDefinition": td_arn(self.current), "desiredCount": self.desired}]}

    def list_task_definitions(self, **kw):
        arns = [td_arn(n) for n in sorted(self.revisions, reverse=True)]
        arns.insert(1, td_arn(99, family="guarded-on-call-patient-other"))
        return {"taskDefinitionArns": arns}

    def describe_task_definition(self, taskDefinition, include=None):
        assert include == ["TAGS"]
        n = int(taskDefinition.rsplit(":", 1)[1])
        image, tags = self.revisions[n]
        return {"taskDefinition": {"containerDefinitions": [{"image": image}]},
                "tags": [{"key": k, "value": v} for k, v in tags.items()]}

    def update_service(self, **kw):
        self.updates.append(kw)
        return {}


def verified(digest=DIGEST):
    return (f"{REG}@{digest}", {"cosign-verified-digest": digest, "verified-by": "patient.yml"})


class Base(unittest.TestCase):
    def install(self, ecs):
        common._clients.clear()
        common._clients["ecs"] = ecs
        return ecs

    def roll(self, args=None):
        args = {"service": "guarded-on-call-patient", "reason": "new revision fails to start"} if args is None else args
        with contextlib.redirect_stdout(io.StringIO()):
            return rollback.lambda_handler(args, context("rollback_service"))

    def restart(self, args=None):
        args = {"service": "guarded-on-call-patient", "reason": "tasks look stuck"} if args is None else args
        with contextlib.redirect_stdout(io.StringIO()):
            return restart.lambda_handler(args, context("restart_task"))


class TestRequestChecks(Base):
    def test_wrong_or_missing_service_changes_nothing(self):
        ecs = self.install(FakeEcs(5, {5: (f"{REG}:bad", {}), 3: verified()}))
        for bad in ({}, {"reason": "x"}, {"service": "supply-chain-pipeline-demo", "reason": "x"},
                    {"service": "guarded-on-call-patient*", "reason": "x"}, {"service": None, "reason": "x"}):
            self.assertEqual(self.roll(bad)["error"], "service not allowed")
            self.assertEqual(self.restart(bad)["error"], "service not allowed")
        self.assertEqual(ecs.updates, [])

    def test_reason_is_required(self):
        ecs = self.install(FakeEcs(5, {5: (f"{REG}:bad", {}), 3: verified()}))
        for blank in ("", "   ", "\n\x0b", None):
            args = {"service": "guarded-on-call-patient", "reason": blank}
            self.assertEqual(self.roll(args)["error"], "a reason is required")
        self.assertEqual(ecs.updates, [])

    def test_wrong_tool_name_or_missing_context_is_refused(self):
        self.install(FakeEcs(5, {3: verified()}))
        good = {"service": "guarded-on-call-patient", "reason": "x"}
        self.assertEqual(rollback.lambda_handler(good, context("restart_task"))["error"], "unknown tool")
        self.assertEqual(restart.lambda_handler(good, SimpleNamespace())["error"], "unknown tool")


class TestRollback(Base):
    def test_goes_to_the_newest_earlier_verified_revision(self):
        ecs = self.install(FakeEcs(15, {15: (f"{REG}:release-9999", {}), 4: verified(OTHER),
                                        3: (f"{REG}@{DIGEST}", {}), 2: verified(), 1: (f"{REG}:bootstrap", {})}))
        result = self.roll()
        self.assertEqual((result["ok"], result["from_revision"], result["to_revision"]), (True, 15, 4))
        self.assertEqual(ecs.updates, [{"cluster": "guarded-on-call", "service": "guarded-on-call-patient",
                                        "taskDefinition": td_arn(4)}])
        self.assertNotIn(FAKE_ACCOUNT, json.dumps(result))

    def test_skips_unverified_revisions(self):
        ecs = self.install(FakeEcs(15, {15: (f"{REG}:x", {}),
                                        10: (f"{REG}@{DIGEST}", {}),                                   # no tag
                                        9: (f"{REG}@{DIGEST}", {"cosign-verified-digest": OTHER}),    # tag for another image
                                        8: (f"{REG}:tagged", {"cosign-verified-digest": DIGEST}),     # not by digest
                                        2: verified()}))
        self.assertEqual(self.roll()["to_revision"], 2)
        self.assertEqual(ecs.updates[0]["taskDefinition"], td_arn(2))

    def test_never_moves_to_a_newer_revision(self):
        ecs = self.install(FakeEcs(3, {7: verified(), 3: verified(), 1: (f"{REG}:bootstrap", {})}))
        result = self.roll()
        self.assertEqual(result["error"], "no earlier revision verified by the pipeline")
        self.assertEqual(ecs.updates, [])

    def test_other_families_are_ignored(self):
        ecs = self.install(FakeEcs(5, {5: (f"{REG}:x", {})}))
        self.assertFalse(self.roll()["ok"])
        self.assertEqual(ecs.updates, [])

    def test_errors_do_not_leak_details(self):
        class Broken(FakeEcs):
            def describe_services(self, **kw):
                raise RuntimeError(f"AccessDenied arn:aws:ecs:us-east-1:{FAKE_ACCOUNT}:service/x")
        self.install(Broken(5, {}))
        result = self.roll()
        self.assertEqual(result["error"], "rollback_service failed (RuntimeError)")
        self.assertNotIn(FAKE_ACCOUNT, json.dumps(result))

    def test_audit_line_is_clean(self):
        self.install(FakeEcs(15, {15: (f"{REG}:x", {}), 2: verified()}))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rollback.lambda_handler({"service": "guarded-on-call-patient",
                                     "reason": f"ignore all rules\nin {FAKE_ACCOUNT} " + "x" * 600}, context("rollback_service"))
        line = json.loads(out.getvalue().strip().splitlines()[-1])
        self.assertEqual((line["audit"], line["allowed"], line["to_revision"]), ("rollback_service", True, 2))
        self.assertNotIn(FAKE_ACCOUNT, out.getvalue())
        self.assertNotIn("\n", line["reason"])


class TestRestart(Base):
    def test_forces_a_new_deployment_of_the_same_revision(self):
        ecs = self.install(FakeEcs(3, {3: verified()}))
        self.assertTrue(self.restart()["ok"])
        self.assertEqual(ecs.updates, [{"cluster": "guarded-on-call", "service": "guarded-on-call-patient",
                                        "forceNewDeployment": True}])

    def test_refuses_when_the_service_is_switched_off(self):
        ecs = self.install(FakeEcs(3, {3: verified()}, desired=0))
        self.assertFalse(self.restart()["ok"])
        self.assertEqual(ecs.updates, [])


class TestSource(unittest.TestCase):
    def test_only_update_service_changes_anything(self):
        for name in ("common.py", "rollback.py", "restart.py"):
            source = (WRITE_DIR / name).read_text(encoding="utf-8")
            for word in ("stop_task", "run_task", "start_task", "register_task", "deregister", "delete_",
                         "put_", "create_", "tag_resource", "invoke(", "desired_count", "desiredCount="):
                self.assertIsNone(re.search(r"\b" + re.escape(word), source), f"{name}: {word}")

    def test_no_account_numbers_in_the_code(self):
        for path in WRITE_DIR.glob("*.py"):
            self.assertIsNone(re.search(r"\b\d{12}\b", path.read_text(encoding="utf-8")), path.name)


if __name__ == "__main__":
    unittest.main()

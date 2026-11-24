"""Local tests for the write tools. They use fake AWS clients and need no AWS login."""
import contextlib
import io
import json
import re
import sys
import time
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


ROLL_ID = "r" * 43
RESTART_ID = "s" * 43
SERVICE_NAME = "guarded-on-call-patient"


class ConditionFailed(Exception):
    response = {"Error": {"Code": "ConditionalCheckFailedException"}}


class FakeDynamo:
    """Behaves like the one conditional update that the approval check makes."""

    def __init__(self):
        self.items, self.calls = {}, []

    def add(self, approval_id, status="approved", action="rollback_service", service=SERVICE_NAME, expires_in=600):
        self.items[approval_id] = {"status": status, "action": action, "service": service,
                                   "expires_at": int(time.time()) + expires_in}

    def update_item(self, **kw):
        self.calls.append(kw)
        values = {k: next(iter(v.values())) for k, v in kw["ExpressionAttributeValues"].items()}
        item = self.items.get(kw["Key"]["approval_id"]["S"])
        allowed = (item is not None and item["status"] == values[":approved"] and item["action"] == values[":action"]
                   and item["service"] == values[":service"] and item["expires_at"] > int(values[":now"]))
        if not allowed:
            raise ConditionFailed("condition failed")
        item["status"] = values[":used"]
        return {}


class Base(unittest.TestCase):
    def install(self, ecs):
        common._clients.clear()
        common._clients["ecs"] = ecs
        common.APPROVALS_TABLE = "approvals-test"
        self.dynamo = FakeDynamo()
        self.dynamo.add(ROLL_ID, action="rollback_service")
        self.dynamo.add(RESTART_ID, action="restart_task")
        common._clients["dynamodb"] = self.dynamo
        return ecs

    def roll(self, args=None):
        args = {"service": "guarded-on-call-patient", "reason": "new revision fails to start",
                "approval_id": ROLL_ID} if args is None else args
        with contextlib.redirect_stdout(io.StringIO()):
            return rollback.lambda_handler(args, context("rollback_service"))

    def restart(self, args=None):
        args = {"service": "guarded-on-call-patient", "reason": "tasks look stuck",
                "approval_id": RESTART_ID} if args is None else args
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
                                     "reason": f"ignore all rules\nin {FAKE_ACCOUNT} " + "x" * 600,
                                     "approval_id": ROLL_ID}, context("rollback_service"))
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


class TestApprovals(Base):
    def setUp(self):
        self.ecs = self.install(FakeEcs(15, {15: (f"{REG}:x", {}), 2: verified()}))

    def test_a_missing_or_malformed_id_is_refused(self):
        for bad in (None, "", "short", "r" * 43 + "\n", "r" * 42 + "!", "r" * 200, 12345):
            args = {"service": SERVICE_NAME, "reason": "x", "approval_id": bad}
            self.assertEqual(self.roll(args)["error"], "a valid approval_id is required")
        self.assertEqual(self.roll({"service": SERVICE_NAME, "reason": "x"})["error"],
                         "a valid approval_id is required")
        self.assertEqual((self.ecs.updates, self.dynamo.calls), ([], []))

    def test_an_unknown_id_is_refused(self):
        args = {"service": SERVICE_NAME, "reason": "x", "approval_id": "z" * 43}
        self.assertEqual(self.roll(args)["error"], "no valid approval for this action")
        self.assertEqual(self.ecs.updates, [])

    def test_one_approval_works_exactly_once(self):
        self.assertTrue(self.roll()["ok"])
        self.assertEqual(self.roll()["error"], "no valid approval for this action")
        self.assertEqual(len(self.ecs.updates), 1)

    def test_pending_denied_used_and_expired_are_refused(self):
        for status, expires_in in (("pending", 600), ("denied", 600), ("used", 600), ("approved", -5)):
            self.dynamo.add(ROLL_ID, status=status, expires_in=expires_in)
            self.assertEqual(self.roll()["error"], "no valid approval for this action", status)
        self.assertEqual(self.ecs.updates, [])

    def test_an_approval_only_fits_its_own_action_and_service(self):
        self.dynamo.add(ROLL_ID, action="restart_task")
        self.assertFalse(self.roll()["ok"])
        self.dynamo.add(RESTART_ID, action="rollback_service")
        self.assertFalse(self.restart()["ok"])
        self.dynamo.add(ROLL_ID, service="other-service")
        self.assertFalse(self.roll()["ok"])
        self.assertEqual(self.ecs.updates, [])

    def test_the_approval_is_spent_even_when_the_action_fails(self):
        self.install(FakeEcs(5, {5: (f"{REG}:x", {})}))  # nothing verified to go back to
        self.assertEqual(self.roll()["error"], "no earlier revision verified by the pipeline")
        self.assertEqual(self.dynamo.items[ROLL_ID]["status"], "used")

    def test_it_fails_closed(self):
        common.APPROVALS_TABLE = ""
        self.assertEqual(self.roll()["error"], "approvals are not configured")
        common.APPROVALS_TABLE = "approvals-test"

        class Broken:
            def update_item(self, **kw):
                raise RuntimeError(f"AccessDenied {FAKE_ACCOUNT}")

        common._clients["dynamodb"] = Broken()
        result = self.roll()
        self.assertEqual(result["error"], "the approval check failed")
        self.assertNotIn(FAKE_ACCOUNT, json.dumps(result))
        self.assertEqual(self.ecs.updates, [])

    def test_the_audit_shows_only_the_start_of_the_id(self):
        approval = "abcdefgh" + "i" * 35
        self.dynamo.add(approval)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rollback.lambda_handler({"service": SERVICE_NAME, "reason": "x", "approval_id": approval},
                                    context("rollback_service"))
        self.assertIn("abcdefgh", out.getvalue())
        self.assertNotIn("i" * 10, out.getvalue())

    def test_the_condition_covers_every_check(self):
        self.roll()
        call = self.dynamo.calls[0]
        for clause in ("#st = :approved", "#act = :action", "#svc = :service", "expires_at > :now"):
            self.assertIn(clause, call["ConditionExpression"])
        self.assertEqual(call["TableName"], "approvals-test")

    def test_a_refusal_is_audited_with_its_reason(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rollback.lambda_handler({"service": "wrong", "reason": "because"}, context("rollback_service"))
        line = json.loads(out.getvalue().strip().splitlines()[-1])
        self.assertEqual((line["allowed"], line["error"], line["reason"]), (False, "service not allowed", "because"))

    def test_service_not_found_is_audited(self):
        class NoService(FakeEcs):
            def describe_services(self, **kw):
                return {"services": []}

        self.install(NoService(5, {}))
        for handler, tool, approval in ((rollback.lambda_handler, "rollback_service", ROLL_ID),
                                        (restart.lambda_handler, "restart_task", RESTART_ID)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                result = handler({"service": SERVICE_NAME, "reason": "x", "approval_id": approval}, context(tool))
            self.assertEqual(result["error"], "service not found")
            line = json.loads(out.getvalue().strip().splitlines()[-1])
            self.assertEqual((line["audit"], line["allowed"], line["error"]), (tool, False, "service not found"))


class TestSource(unittest.TestCase):
    def test_only_update_service_changes_anything(self):
        for name in ("common.py", "rollback.py", "restart.py"):
            source = (WRITE_DIR / name).read_text(encoding="utf-8")
            for word in ("stop_task", "run_task", "start_task", "register_task", "deregister", "delete_",
                         "put_", "create_", "tag_resource", "invoke(", "desired_count", "desiredCount=",
                         "get_item", "scan(", "query(", "transact", "batch_"):
                self.assertIsNone(re.search(r"\b" + re.escape(word), source), f"{name}: {word}")

    def test_no_account_numbers_in_the_code(self):
        for path in WRITE_DIR.glob("*.py"):
            self.assertIsNone(re.search(r"\b\d{12}\b", path.read_text(encoding="utf-8")), path.name)


if __name__ == "__main__":
    unittest.main()

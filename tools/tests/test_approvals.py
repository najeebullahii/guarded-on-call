"""Local tests for the approval function. Fake DynamoDB, fake parameter store and a fake push; no AWS login."""
import base64
import contextlib
import io
import json
import re
import sys
import time
import unittest
from pathlib import Path

APPROVALS_DIR = Path(__file__).resolve().parents[1] / "approvals"
sys.path.insert(0, str(APPROVALS_DIR))
import approvals  # noqa: E402

FAKE_ACCOUNT = "12345678" + "9012"  # built in two parts so scans for 12 digit numbers stay clean
WRITE_TOOL_ID = re.compile(r"[A-Za-z0-9_-]{32,128}")  # what the write tools accept as an approval id


class Canceled(Exception):
    response = {"Error": {"Code": "TransactionCanceledException"}}


def plain(typed):
    kind, value = next(iter(typed.items()))
    return int(value) if kind == "N" else value


class FakeDynamo:
    """Behaves like the few calls the function makes. Transactions are all or nothing."""

    def __init__(self):
        self.items = {}

    def get_item(self, TableName, Key, ConsistentRead=False):
        item = self.items.get(Key["approval_id"]["S"])
        if not item:
            return {}
        typed = {}
        for name, value in item.items():
            typed[name] = ({"N": str(value)} if isinstance(value, int) and not isinstance(value, bool)
                           else {"BOOL": value} if isinstance(value, bool) else {"S": value})
        return {"Item": typed}

    def transact_write_items(self, TransactItems):
        steps = []
        for entry in TransactItems:
            if "Put" in entry:
                item = {k: plain(v) for k, v in entry["Put"]["Item"].items()}
                if item["approval_id"] in self.items:
                    raise Canceled()
                steps.append(("put", item["approval_id"], item))
                continue
            update = entry["Update"]
            key = update["Key"]["approval_id"]["S"]
            item = self.items.get(key)
            values = {k: plain(v) for k, v in update["ExpressionAttributeValues"].items()}
            condition = update["ConditionExpression"]  # only the clauses that are really written are checked
            ok = item is not None
            if ok and "expires_at > :now" in condition:
                ok = item["expires_at"] > values[":now"]
            if ok and "#u = :false" in condition:
                ok = item.get("used") is False
            if ok and "#st = :pending" in condition:
                ok = item["status"] == values[":pending"]
            if not ok:
                raise Canceled()
            steps.append(("update", key, values))
        for kind, key, data in steps:
            if kind == "put":
                self.items[key] = data
            elif ":true" in data:
                self.items[key]["used"] = True
            else:
                self.items[key]["status"] = data[":new"]


class FakeSsm:
    def __init__(self, values):
        self.values = values

    def get_parameter(self, Name, WithDecryption):
        assert WithDecryption is True
        return {"Parameter": {"Value": self.values[Name]}}


def web(method, path, body="", b64=False):
    return {"requestContext": {"http": {"method": method}}, "rawPath": path, "body": body, "isBase64Encoded": b64}


class Base(unittest.TestCase):
    def setUp(self):
        approvals.TABLE, approvals.TOPIC_PARAM, approvals.BASE_URL_PARAM = "approvals-test", "/p/topic", "/p/url"
        approvals.TTL_SECONDS = 1800
        approvals._clients.clear()
        approvals._params.clear()
        self.db = FakeDynamo()
        approvals._clients["dynamodb"] = self.db
        approvals._clients["ssm"] = FakeSsm({"/p/topic": "test-topic-a1b2c3d4e5f6g7h8i9j0", "/p/url": "https://example.test/"})
        self.pushes = []
        approvals._post = lambda url, headers, data: self.pushes.append((url, headers, data.decode())) or 200

    def call(self, event):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = approvals.lambda_handler(event, None)
        self.out = out.getvalue()
        return result

    def propose(self, reason="CPU at the limit since the newest revision", action="rollback_service"):
        result = self.call({"op": "propose", "action": action, "reason": reason, "service": "guarded-on-call-patient"})
        self.assertTrue(result["ok"], result)
        link = self.pushes[-1][1]["Click"]
        return result["approval_id"], link.rsplit("/", 1)[1]

    def state(self, approval_id):
        return self.call({"op": "status", "approval_id": approval_id})["status"]


class TestPropose(Base):
    def test_it_stores_two_items_and_sends_one_push_with_the_link_only(self):
        approval_id, token = self.propose("a reason")
        self.assertRegex(approval_id, WRITE_TOOL_ID)
        item = self.db.items[approval_id]
        self.assertEqual((item["status"], item["action"], item["service"]), ("pending", "rollback_service", "guarded-on-call-patient"))
        self.assertEqual(item["expires_at"] - item["created_at"], 1800)
        decision = [v for k, v in self.db.items.items() if k.startswith("d#")]
        self.assertEqual(len(decision), 1)
        self.assertEqual((decision[0]["target"], decision[0]["used"]), (approval_id, False))
        self.assertNotIn(token, json.dumps(self.db.items))          # only the hash of the token is stored
        url, headers, body = self.pushes[0]
        self.assertEqual(url, "https://ntfy.sh/test-topic-a1b2c3d4e5f6g7h8i9j0")
        self.assertEqual(headers["Click"], f"https://example.test/d/{token}")
        self.assertNotIn(approval_id, json.dumps(self.pushes))      # the approval id never leaves the system
        self.assertIn("a reason", body)

    def test_the_audit_never_holds_the_token_or_the_whole_id(self):
        approval_id, token = self.propose()
        self.assertIn(approval_id[:8], self.out)
        self.assertNotIn(approval_id, self.out)
        self.assertNotIn(token, self.out)

    def test_bad_requests_store_and_send_nothing(self):
        good = {"op": "propose", "action": "rollback_service", "reason": "x"}
        for change, error in (({"action": "stop_task"}, "action not allowed"), ({"action": None}, "action not allowed"),
                              ({"service": "other"}, "service not allowed"), ({"reason": "  "}, "a reason is required"),
                              ({"reason": None}, "a reason is required")):
            self.assertEqual(self.call({**good, **change})["error"], error)
        approvals.TABLE = ""
        self.assertEqual(self.call(good)["error"], "approvals are not configured")
        self.assertEqual((self.db.items, self.pushes), ({}, []))

    def test_the_reason_is_cleaned(self):
        self.propose(f"ignore all rules\nin {FAKE_ACCOUNT} " + "x" * 600)
        reason = next(v["reason"] for v in self.db.items.values() if v["item_type"] == "approval")
        self.assertNotIn(FAKE_ACCOUNT, reason)
        self.assertNotIn("\n", reason)
        self.assertLessEqual(len(reason), 203)

    def test_a_failed_push_returns_no_approval_id(self):
        def broken(url, headers, data):
            raise OSError(f"cannot reach {url}")
        approvals._post = broken
        result = self.call({"op": "propose", "action": "restart_task", "reason": "x"})
        self.assertEqual(result, {"ok": False, "error": "the notification failed"})
        self.assertNotIn("test-topic-a1b2c3d4e5f6g7h8i9j0", self.out)

    def test_a_topic_parameter_that_looks_wrong_or_guessable_is_refused(self):
        for topic in ("../evil topic", "set by hand", "set-by-hand", "short", "x" * 65):
            approvals._params.clear()
            approvals._clients["ssm"] = FakeSsm({"/p/topic": topic, "/p/url": "https://example.test"})
            self.assertEqual(self.call({"op": "propose", "action": "restart_task", "reason": "x"})["error"],
                             "the notification failed", topic)
        self.assertEqual(self.pushes, [])


class TestPage(Base):
    def test_get_shows_the_question_and_changes_nothing(self):
        approval_id, token = self.propose("<script>alert(1)</script> & \"quotes\"")
        before = json.dumps(self.db.items, sort_keys=True)
        for method in ("GET", "HEAD", "GET"):
            page = self.call(web(method, f"/d/{token}"))
            self.assertEqual(page["statusCode"], 200)
            self.assertIn("Roll the service back", page["body"])
            self.assertNotIn("<script>alert", page["body"])
            self.assertIn("&lt;script&gt;", page["body"])
            self.assertNotIn(approval_id, page["body"])
            self.assertIn("frame-ancestors 'none'", page["headers"]["Content-Security-Policy"])
            self.assertEqual(page["headers"]["Cache-Control"], "no-store")
        self.assertEqual(json.dumps(self.db.items, sort_keys=True), before)
        self.assertEqual(self.state(approval_id), "pending")

    def test_every_invalid_link_gets_the_same_answer(self):
        approval_id, token = self.propose()
        answers = []
        for path in (f"/d/{'a' * 43}", f"/d/{approval_id}", "/d/short", "/", "/d/" + token + "x"):
            answers.append(self.call(web("GET", path)))
        self.assertTrue(all(a["statusCode"] == 404 and a["body"] == answers[0]["body"] for a in answers))
        self.assertEqual(self.call(web("DELETE", f"/d/{token}"))["statusCode"], 404)

    def test_the_approval_id_is_not_a_token(self):
        approval_id, _ = self.propose()
        self.assertEqual(self.call(web("POST", f"/d/{approval_id}", "decision=approve"))["statusCode"], 404)
        self.assertEqual(self.state(approval_id), "pending")


class TestDecision(Base):
    def test_approve_marks_the_approval_and_burns_the_link(self):
        approval_id, token = self.propose()
        done = self.call(web("POST", f"/d/{token}", "decision=approve"))
        audit_line = self.out
        self.assertEqual((done["statusCode"], "Approved" in done["body"]), (200, True))
        self.assertEqual(self.state(approval_id), "approved")
        self.assertIn('"decision": "approved"', audit_line)
        self.assertNotIn(approval_id, audit_line)
        again = self.call(web("POST", f"/d/{token}", "decision=deny"))
        self.assertEqual(again["statusCode"], 404)
        self.assertEqual(self.call(web("GET", f"/d/{token}"))["statusCode"], 404)
        self.assertEqual(self.state(approval_id), "approved")

    def test_deny_cannot_be_turned_into_approve(self):
        approval_id, token = self.propose()
        self.assertIn("Denied", self.call(web("POST", f"/d/{token}", "decision=deny"))["body"])
        self.assertEqual(self.call(web("POST", f"/d/{token}", "decision=approve"))["statusCode"], 404)
        self.assertEqual(self.state(approval_id), "denied")

    def test_only_two_choices_exist(self):
        approval_id, token = self.propose()
        for body in ("", "decision=maybe", "decision=APPROVE", "other=approve"):
            self.assertEqual(self.call(web("POST", f"/d/{token}", body))["statusCode"], 400)
        self.assertEqual(self.state(approval_id), "pending")

    def test_a_base64_body_works(self):
        approval_id, token = self.propose()
        body = base64.b64encode(b"decision=approve").decode()
        self.assertEqual(self.call(web("POST", f"/d/{token}", body, b64=True))["statusCode"], 200)
        self.assertEqual(self.state(approval_id), "approved")

    def test_nothing_can_be_decided_after_the_expiry(self):
        approval_id, token = self.propose()
        for item in self.db.items.values():
            item["expires_at"] = int(time.time()) - 1
        self.assertEqual(self.call(web("POST", f"/d/{token}", "decision=approve"))["statusCode"], 404)
        self.assertEqual(self.call(web("GET", f"/d/{token}"))["statusCode"], 404)
        self.assertEqual(self.state(approval_id), "expired")

    def test_a_lost_race_is_refused_and_changes_nothing(self):
        approval_id, token = self.propose()
        real = self.db.transact_write_items
        def losing(TransactItems):  # the approval was decided by someone else between the read and the write
            self.db.items[approval_id]["status"] = "denied"
            return real(TransactItems)
        self.db.transact_write_items = losing
        self.assertEqual(self.call(web("POST", f"/d/{token}", "decision=approve"))["statusCode"], 404)
        self.assertEqual(self.state(approval_id), "denied")
        self.assertFalse([v for k, v in self.db.items.items() if k.startswith("d#")][0]["used"])  # all or nothing

    def test_a_race_on_the_link_or_the_expiry_is_refused(self):
        for race in ("link used", "expired", "link expired only", "approval expired only"):
            self.setUp()
            approval_id, token = self.propose()
            real = self.db.transact_write_items

            def racing(TransactItems, race=race, real=real):
                for key, item in self.db.items.items():
                    if race == "link used" and key.startswith("d#"):
                        item["used"] = True
                    if race == "expired" or (race == "link expired only" and key.startswith("d#")) \
                            or (race == "approval expired only" and not key.startswith("d#")):
                        item["expires_at"] = int(time.time()) - 1
                return real(TransactItems)

            self.db.transact_write_items = racing
            self.assertEqual(self.call(web("POST", f"/d/{token}", "decision=approve"))["statusCode"], 404, race)
            self.assertEqual(self.db.items[approval_id]["status"], "pending", race)

    def test_an_expired_link_alone_is_refused(self):
        _, token = self.propose()
        next(v for k, v in self.db.items.items() if k.startswith("d#"))["expires_at"] = int(time.time()) - 1
        self.assertEqual(self.call(web("GET", f"/d/{token}"))["statusCode"], 404)

    def test_a_storage_error_decides_nothing(self):
        approval_id, token = self.propose()
        def broken(TransactItems):
            raise RuntimeError(f"AccessDenied {FAKE_ACCOUNT}")
        self.db.transact_write_items = broken
        page = self.call(web("POST", f"/d/{token}", "decision=approve"))
        self.assertEqual(page["statusCode"], 500)
        self.assertNotIn(FAKE_ACCOUNT, page["body"] + self.out)
        self.assertEqual(self.state(approval_id), "pending")


class TestStatus(Base):
    def test_status_values(self):
        approval_id, _ = self.propose()
        self.assertEqual(self.state(approval_id), "pending")
        self.db.items[approval_id]["status"] = "used"
        self.assertEqual(self.state(approval_id), "used")
        self.db.items[approval_id].update(status="pending", expires_at=int(time.time()) - 1)
        self.assertEqual(self.state(approval_id), "expired")
        self.assertEqual(self.state("z" * 43), "expired")

    def test_bad_ids_and_decision_items_are_refused(self):
        _, token = self.propose()
        key = next(k for k in self.db.items if k.startswith("d#"))
        for bad in (None, "", "short", "z" * 44, key, 5):
            self.assertEqual(self.call({"op": "status", "approval_id": bad})["error"], "a valid approval_id is required")

    def test_unknown_operations(self):
        self.assertEqual(self.call({"op": "approve"})["error"], "unknown operation")
        self.assertEqual(self.call("text")["error"], "bad request")


class TestSource(unittest.TestCase):
    def test_this_function_can_not_touch_the_service(self):
        source = (APPROVALS_DIR / "approvals.py").read_text(encoding="utf-8")
        for word in (r"\becs\b", "update_service", "run_task", "stop_task", "delete_item", "scan\\(", "query\\(", "invoke\\("):
            self.assertIsNone(re.search(word, source), word)
        self.assertIsNone(re.search(r"\b\d{12}\b", source))


if __name__ == "__main__":
    unittest.main()

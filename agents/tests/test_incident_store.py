"""Local tests for the incident store. A fake DynamoDB that follows the conditions; no AWS."""
import sys
import unittest
from pathlib import Path

AGENTS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENTS_DIR))
import incident_store  # noqa: E402

T0 = 1_800_000_000
KEY = "service#guarded-on-call-patient"


class Rejected(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeDynamo:
    def __init__(self, item=None):
        self.item = item
        self.updates = []

    def get_item(self, TableName, Key, ConsistentRead=False):
        if Key != incident_store.key():
            return {}
        return {"Item": dict(self.item)} if self.item else {}

    def update_item(self, TableName, Key, UpdateExpression, ConditionExpression, ExpressionAttributeNames, ExpressionAttributeValues):
        self.updates.append((UpdateExpression, ConditionExpression))
        if not self.item:
            raise Rejected("ConditionalCheckFailedException")
        values = {name: next(iter(typed.values())) for name, typed in ExpressionAttributeValues.items()}
        status = self.item["status"]["S"]
        if ConditionExpression == "#s = :requested AND expires_at > :now":
            ok = status == "requested" and int(self.item["expires_at"]["N"]) > int(values[":now"])
            if ok:
                self.item["status"] = {"S": "running"}
                self.item["started_at"] = {"N": values[":now"]}
        elif ConditionExpression == "#s = :running":
            ok = status == "running"
            if ok:
                self.item["status"] = {"S": "closed"}
                self.item["outcome"] = {"S": values[":outcome"]}
                self.item["closed_at"] = {"N": values[":now"]}
        else:
            raise AssertionError("unexpected condition " + ConditionExpression)
        if not ok:
            raise Rejected("ConditionalCheckFailedException")


def waiting(expires=T0 + 1800, status="requested"):
    return {"incident_id": {"S": KEY}, "status": {"S": status}, "signal": {"S": "task_exited"}, "reason": {"S": "why"},
            "event_time": {"S": "2026-11-27T10:59:01Z"}, "requested_at": {"N": str(T0)}, "expires_at": {"N": str(expires)}}


class StoreTests(unittest.TestCase):
    def test_get_incident_returns_plain_values(self):
        got = incident_store.get_incident(FakeDynamo(waiting()), "t")
        self.assertEqual(got["status"], "requested")
        self.assertEqual(got["expires_at"], T0 + 1800)
        self.assertEqual(got["signal"], "task_exited")
        self.assertIsNone(incident_store.get_incident(FakeDynamo(None), "t"))

    def test_claim_works_once(self):
        db = FakeDynamo(waiting())
        self.assertTrue(incident_store.claim(db, "t", T0 + 5))
        self.assertEqual(db.item["status"]["S"], "running")
        self.assertFalse(incident_store.claim(db, "t", T0 + 6))

    def test_claim_refuses_an_expired_lock_and_a_missing_item(self):
        self.assertFalse(incident_store.claim(FakeDynamo(waiting(expires=T0 + 10)), "t", T0 + 10))
        self.assertFalse(incident_store.claim(FakeDynamo(None), "t", T0))

    def test_close_works_only_from_running_and_keeps_the_expiry(self):
        db = FakeDynamo(waiting(status="running"))
        self.assertTrue(incident_store.close(db, "t", "acted", T0 + 60))
        self.assertEqual(db.item["status"]["S"], "closed")
        self.assertEqual(db.item["outcome"]["S"], "acted")
        self.assertEqual(db.item["expires_at"]["N"], str(T0 + 1800))
        self.assertFalse(incident_store.close(db, "t", "again", T0 + 61))
        self.assertFalse(incident_store.close(FakeDynamo(waiting()), "t", "x", T0))

    def test_the_outcome_is_cut(self):
        db = FakeDynamo(waiting(status="running"))
        incident_store.close(db, "t", "x" * 500, T0)
        self.assertLessEqual(len(db.item["outcome"]["S"]), 100)

    def test_other_errors_are_not_hidden(self):
        class Broken(FakeDynamo):
            def update_item(self, **kwargs):
                raise Rejected("ProvisionedThroughputExceededException")

        with self.assertRaises(Rejected):
            incident_store.claim(Broken(waiting()), "t", T0)

    def test_the_item_is_never_deleted(self):
        db = FakeDynamo(waiting())
        self.assertFalse(hasattr(db, "delete_item"))
        incident_store.work_once(db, "t", lambda incident: {"outcome": "acted"}, now=lambda: T0 + 1)
        self.assertIsNotNone(db.item)


class WorkTests(unittest.TestCase):
    def test_a_waiting_incident_is_worked_and_closed(self):
        db = FakeDynamo(waiting())
        seen = []
        outcome = incident_store.work_once(db, "t", lambda incident: seen.append(incident) or {"outcome": "no_trouble"}, now=lambda: T0 + 1)
        self.assertEqual(outcome, "no_trouble")
        self.assertEqual(seen[0]["signal"], "task_exited")
        self.assertEqual((db.item["status"]["S"], db.item["outcome"]["S"]), ("closed", "no_trouble"))

    def test_nothing_waits(self):
        calls = []
        for item in (None, waiting(status="running"), waiting(status="closed"), waiting(expires=T0 + 1)):
            db = FakeDynamo(item)
            self.assertIsNone(incident_store.work_once(db, "t", lambda i: calls.append(i), now=lambda: T0 + 5))
            self.assertEqual(db.updates, [])  # not even a try to take it
        self.assertEqual(calls, [])

    def test_a_handler_error_still_closes_the_incident(self):
        db = FakeDynamo(waiting())

        def boom(incident):
            raise RuntimeError("x")

        self.assertEqual(incident_store.work_once(db, "t", boom, now=lambda: T0 + 1), "error:RuntimeError")
        self.assertEqual(db.item["status"]["S"], "closed")

    def test_a_handler_that_returns_nonsense_is_recorded_as_unknown(self):
        db = FakeDynamo(waiting())
        self.assertEqual(incident_store.work_once(db, "t", lambda i: "text", now=lambda: T0 + 1), "unknown")

    def test_a_lost_claim_means_no_work(self):
        class Lost(FakeDynamo):
            def update_item(self, **kwargs):
                raise Rejected("ConditionalCheckFailedException")

        calls = []
        self.assertIsNone(incident_store.work_once(Lost(waiting()), "t", lambda i: calls.append(i), now=lambda: T0 + 1))
        self.assertEqual(calls, [])

    def test_watch_works_one_incident_once_and_sleeps_between_polls(self):
        db = FakeDynamo(waiting())
        sleeps, logs, calls = [], [], []
        incident_store.watch(db, "t", lambda i: calls.append(i) or {"outcome": "acted"}, poll_seconds=7, rounds=3,
                             sleep=sleeps.append, now=lambda: T0 + 1, log=logs.append)
        self.assertEqual(len(calls), 1)
        self.assertEqual(sleeps, [7, 7])
        self.assertEqual(logs, ["incident closed: acted"])


if __name__ == "__main__":
    unittest.main()

"""Tests of the rollback target and the verified marks in list_revisions."""
import importlib.util
import json
import unittest
from pathlib import Path

HANDLER_PATH = Path(__file__).resolve().parents[1] / "read" / "handler.py"
spec = importlib.util.spec_from_file_location("read_handler_for_revisions", HANDLER_PATH)
handler = importlib.util.module_from_spec(spec)
spec.loader.exec_module(handler)

FAMILY = "guarded-on-call-patient"


FAKE_ACCOUNT = "0000" + "0000" + "0000"


def arn(n, family=FAMILY):
    return f"arn:aws:ecs:us-east-1:{FAKE_ACCOUNT}:task-definition/{family}:{n}"


def digest(letter):
    return "sha256:" + letter * 64


def revision(image_digest=None, tag=None, env=None, image_tag="release-1"):
    """One fake revision. With image_digest the image is pinned; tag is the pipeline's tag value."""
    image = "example.invalid/" + FAMILY
    image = image + "@" + image_digest if image_digest else image + ":" + image_tag
    return {
        "image": image,
        "tags": {"cosign-verified-digest": tag} if tag else {},
        "env": env if env is not None else {"APP_VERSION": "v1"},
    }


class FakeEcs:
    def __init__(self, revisions, current):
        self.revisions = revisions
        self.current = current
        self.described = []

    def list_task_definitions(self, **kw):
        assert kw["familyPrefix"] == FAMILY
        return {"taskDefinitionArns": [arn(n) for n in sorted(self.revisions, reverse=True)]}

    def describe_task_definition(self, taskDefinition, **kw):
        n = int(taskDefinition.rsplit(":", 1)[1])
        self.described.append(n)
        r = self.revisions[n]
        out = {
            "taskDefinition": {
                "taskDefinitionArn": arn(n),
                "revision": n,
                "cpu": "256",
                "memory": "512",
                "containerDefinitions": [
                    {"image": r["image"], "environment": [{"name": k, "value": v} for k, v in r["env"].items()]}
                ],
            }
        }
        if "TAGS" in kw.get("include", []):
            out["tags"] = [{"key": k, "value": v} for k, v in r["tags"].items()]
        return out

    def describe_services(self, **kw):
        return {"services": [{"taskDefinition": arn(self.current)}]}


class Base(unittest.TestCase):
    def run_tool(self, revisions, current, args=None):
        self.ecs = FakeEcs(revisions, current)
        handler._clients.clear()
        handler._clients["ecs"] = self.ecs
        self.addCleanup(handler._clients.clear)
        return handler.list_revisions(args or {})


class TestVerifiedAndTarget(Base):
    def test_marks_verified_revisions_and_names_the_target(self):
        revisions = {
            20: revision(digest("c")),  # current, the pipeline did not mark it
            19: revision(digest("b"), tag=digest("b")),
            18: revision(digest("a"), tag=digest("a")),
        }
        result = self.run_tool(revisions, current=20)
        marks = {r["revision"]: r["verified"] for r in result["revisions_newest_first"]}
        self.assertEqual(marks, {20: False, 19: True, 18: True})
        self.assertEqual(result["rollback_target"]["revision"], 19)
        self.assertEqual(result["rollback_target"]["image"], FAMILY + "@sha256:" + "b" * 12)

    def test_revisions_that_are_not_older_than_the_current_one_are_skipped(self):
        revisions = {
            20: revision(digest("d"), tag=digest("d")),
            19: revision(digest("c"), tag=digest("c")),
            18: revision(digest("b")),  # current
            17: revision(digest("a"), tag=digest("a")),
        }
        result = self.run_tool(revisions, current=18)
        self.assertEqual(result["rollback_target"]["revision"], 17)

    def test_an_image_without_a_digest_is_never_verified(self):
        revisions = {
            5: revision(),  # current
            4: revision(tag=digest("a"), image_tag="release-4"),  # tag present, image not pinned
            3: revision(digest("b"), tag=digest("c")),  # tag holds another digest
        }
        result = self.run_tool(revisions, current=5)
        self.assertEqual([r["verified"] for r in result["revisions_newest_first"]], [False, False, False])
        self.assertIsNone(result["rollback_target"])
        self.assertIsNone(result["current_vs_rollback_target"])

    def test_the_comparison_with_the_target_names_changes_only(self):
        revisions = {
            9: revision(digest("b"), env={"APP_VERSION": "SECRET-NEW", "FAULT_MODE": "x"}),
            8: revision(digest("a"), tag=digest("a"), env={"APP_VERSION": "SECRET-OLD", "DATABASE_URL": "sqlite:///x"}),
        }
        result = self.run_tool(revisions, current=9)
        change = result["current_vs_rollback_target"]
        self.assertEqual(change["target_revision"], 8)
        self.assertTrue(change["image_changed"])
        self.assertEqual(change["env_added"], ["FAULT_MODE"])
        self.assertEqual(change["env_removed"], ["DATABASE_URL"])
        self.assertEqual(change["env_value_changed"], ["APP_VERSION"])
        text = json.dumps(result)
        self.assertNotIn("SECRET", text)
        self.assertNotIn("sqlite", text)

    def test_the_existing_comparison_with_the_next_older_revision_is_kept(self):
        revisions = {
            3: revision(digest("c")),
            2: revision(digest("b"), tag=digest("b")),
            1: revision(digest("a"), tag=digest("a")),
        }
        result = self.run_tool(revisions, current=3)
        newest = result["revisions_newest_first"][0]
        self.assertEqual(newest["changes_vs_older_revision"]["older_revision"], 2)
        self.assertIsNone(result["revisions_newest_first"][-1]["changes_vs_older_revision"])


class TestLimits(Base):
    def test_no_target_when_nothing_is_verified(self):
        revisions = {n: revision(digest("a")) for n in range(1, 6)}
        result = self.run_tool(revisions, current=5)
        self.assertIsNone(result["rollback_target"])

    def test_the_search_stops_after_30_revisions(self):
        revisions = {n: revision(digest("a")) for n in range(61, 101)}  # 40 unverified, current is 100
        revisions[60] = revision(digest("b"), tag=digest("b"))  # verified, but 40 below the current one
        result = self.run_tool(revisions, current=100)
        self.assertIsNone(result["rollback_target"])
        self.assertLessEqual(len(set(self.ecs.described)), 32)

    def test_a_verified_revision_inside_the_limit_is_found_with_few_calls(self):
        revisions = {n: revision(digest("a")) for n in range(61, 101)}
        revisions[99] = revision(digest("b"), tag=digest("b"))
        result = self.run_tool(revisions, current=100)
        self.assertEqual(result["rollback_target"]["revision"], 99)
        self.assertLessEqual(len(set(self.ecs.described)), 7)

    def test_other_families_with_the_same_prefix_are_ignored(self):
        class TwoFamilies(FakeEcs):
            def list_task_definitions(self, **kw):
                return {"taskDefinitionArns": [arn(9, FAMILY + "-other")] + [arn(n) for n in sorted(self.revisions, reverse=True)]}

        revisions = {2: revision(digest("b")), 1: revision(digest("a"), tag=digest("a"))}
        self.ecs = TwoFamilies(revisions, 2)
        handler._clients.clear()
        handler._clients["ecs"] = self.ecs
        self.addCleanup(handler._clients.clear)
        result = handler.list_revisions({})
        self.assertEqual([r["revision"] for r in result["revisions_newest_first"]], [2, 1])
        self.assertEqual(result["rollback_target"]["revision"], 1)


if __name__ == "__main__":
    unittest.main()

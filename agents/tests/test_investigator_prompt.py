"""Tests for the investigator's prompt (Stage 9). Plain text checks: no AWS, no model, no Strands.

They pin short phrases, not the whole prompt, so the wording can still be improved."""
import ast
import json
import sys
import unittest
from pathlib import Path

AGENTS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENTS_DIR))
import investigator_prompt  # noqa: E402

PROMPT = investigator_prompt.SYSTEM_PROMPT
ANSWER_KEYS = {"diagnosis", "evidence", "proposed_fix", "confidence", "summary"}
CAUSES = ["crash-loop", "out-of-memory", "bad-env-var", "missing-image-tag", "failing-health-check",
          "overload", "benign-noise"]


def parse_agents_file(name):
    return ast.parse((AGENTS_DIR / name).read_text(encoding="utf-8"))


class PromptTextTests(unittest.TestCase):
    def test_version_is_stage9_1(self):
        self.assertEqual(investigator_prompt.PROMPT_VERSION, "stage9-1")

    def test_prompt_is_a_long_string(self):
        self.assertIsInstance(PROMPT, str)
        self.assertGreater(len(PROMPT), 1000)

    def test_rollback_target_sentences_are_present(self):
        phrases = [
            "rollback_target.revision",
            "current_vs_rollback_target",
            "running tasks of that revision",
            "An older revision is not healthy just because it is older",
            "no verified revision exists below the current one",
            "250 characters",
        ]
        for phrase in phrases:
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, PROMPT)

    def test_rollback_instruction_comes_before_the_answer_format(self):
        self.assertLess(PROMPT.index("rollback_target.revision"), PROMPT.index("Answer with exactly one JSON object"))

    def test_answer_format_line_is_valid_json_with_the_five_keys(self):
        lines = [line for line in PROMPT.splitlines() if line.startswith('{"diagnosis"')]
        self.assertEqual(len(lines), 1)
        self.assertEqual(set(json.loads(lines[0])), ANSWER_KEYS)

    def test_the_seven_causes_are_listed(self):
        for cause in CAUSES:
            with self.subTest(cause=cause):
                self.assertIn("- " + cause + ":", PROMPT)


class PromptWiringTests(unittest.TestCase):
    def test_prompt_module_has_no_imports(self):
        tree = parse_agents_file("investigator_prompt.py")
        imports = [n for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))]
        self.assertEqual(imports, [])

    def test_investigate_imports_the_prompt_from_the_module(self):
        tree = parse_agents_file("investigate.py")
        found = [n for n in tree.body if isinstance(n, ast.ImportFrom) and n.module == "investigator_prompt"
                 and "SYSTEM_PROMPT" in [a.name for a in n.names]]
        self.assertEqual(len(found), 1)

    def test_investigate_has_no_second_copy_of_the_prompt(self):
        tree = parse_agents_file("investigate.py")
        for node in tree.body:
            if isinstance(node, ast.Assign):
                names = [t.id for t in node.targets if isinstance(t, ast.Name)]
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                names = [node.target.id]
            else:
                names = []
            self.assertNotIn("SYSTEM_PROMPT", names)


if __name__ == "__main__":
    unittest.main()

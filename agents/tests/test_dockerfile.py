"""Checks of the agents image recipe that need no Docker: the Dockerfile, the module list and the lock file."""
import ast
import re
import unittest
from pathlib import Path

AGENTS_DIR = Path(__file__).resolve().parents[1]
DOCKERFILE = AGENTS_DIR / "Dockerfile"


def instructions():
    """The Dockerfile as a list of (INSTRUCTION, rest), with continued lines joined."""
    result, pending = [], ""
    for raw in DOCKERFILE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.endswith("\\"):
            pending += line[:-1] + " "
            continue
        full = (pending + line).strip()
        pending = ""
        name, _, rest = full.partition(" ")
        result.append((name.upper(), rest.strip()))
    return result


def copied_files():
    files = []
    for name, rest in instructions():
        if name == "COPY":
            tokens = [t for t in rest.split() if not t.startswith("--")]
            files.extend(tokens[:-1])
    return files


def lock_pins():
    pins = {}
    for line in (AGENTS_DIR / "requirements.lock.txt").read_text(encoding="utf-8").splitlines():
        if "==" in line and not line.startswith("#"):
            name, _, version = line.partition("==")
            pins[name.strip().lower().replace("_", "-")] = version.strip()
    return pins


class DockerfileTests(unittest.TestCase):
    def test_the_base_image_is_python_3_14(self):
        self.assertTrue(instructions()[0][1].startswith("python:3.14"))
        self.assertEqual(instructions()[0][0], "FROM")

    def test_it_runs_as_a_user_that_is_not_root(self):
        users = [rest for name, rest in instructions() if name == "USER"]
        self.assertTrue(users)
        self.assertNotIn(users[-1].split(":")[0], ("root", "0"))

    def test_it_exposes_only_the_port_of_the_runtime_contract(self):
        ports = [rest for name, rest in instructions() if name == "EXPOSE"]
        self.assertEqual(ports, ["8080"])

    def test_it_starts_runtime_main(self):
        commands = [rest for name, rest in instructions() if name == "CMD"]
        self.assertEqual(len(commands), 1)
        self.assertIn("runtime_main.py", commands[0])

    def test_it_installs_the_lock_file(self):
        self.assertIn("requirements.lock.txt", copied_files())
        runs = [rest for name, rest in instructions() if name == "RUN"]
        self.assertTrue(any("-r requirements.lock.txt" in run for run in runs))

    def test_only_named_files_that_exist_are_copied(self):
        for source in copied_files():
            with self.subTest(source=source):
                self.assertNotIn(source, (".", "*", "./"))
                self.assertFalse(source.endswith("/"))
                self.assertTrue((AGENTS_DIR / source).is_file(), source + " does not exist")

    def test_the_laptop_tools_are_not_shipped(self):
        for name in ("run_incident.py", "score.py", "Dockerfile"):
            self.assertNotIn(name, copied_files())

    def test_every_local_module_that_a_copied_module_imports_is_copied(self):
        copied = set(copied_files())
        self.assertIn("runtime_main.py", copied)
        for source in sorted(f for f in copied if f.endswith(".py")):
            tree = ast.parse((AGENTS_DIR / source).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name.split(".")[0] for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    names = [node.module.split(".")[0]]
                else:
                    continue
                for name in names:
                    if (AGENTS_DIR / (name + ".py")).is_file():
                        with self.subTest(module=source, imports=name):
                            self.assertIn(name + ".py", copied)


class LockFileTests(unittest.TestCase):
    def test_every_pinned_requirement_is_in_the_lock_file_at_the_same_version(self):
        pins = lock_pins()
        for line in (AGENTS_DIR / "requirements.txt").read_text(encoding="utf-8").splitlines():
            match = re.match(r"^([A-Za-z0-9_.-]+)(\[[^\]]*\])?==(\S+)$", line.strip())
            if not match:
                continue
            name, version = match.group(1).lower().replace("_", "-"), match.group(3)
            with self.subTest(package=name):
                self.assertEqual(pins.get(name), version)

    def test_the_lock_file_pins_every_package_exactly(self):
        lines = [l.strip() for l in (AGENTS_DIR / "requirements.lock.txt").read_text(encoding="utf-8").splitlines()]
        packages = [l for l in lines if l and not l.startswith("#")]
        self.assertTrue(packages)
        for line in packages:
            with self.subTest(line=line):
                self.assertRegex(line, r"^[A-Za-z0-9_.-]+==[A-Za-z0-9_.+-]+$")


if __name__ == "__main__":
    unittest.main()

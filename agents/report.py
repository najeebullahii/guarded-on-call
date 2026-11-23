"""The pure logic of the investigator agent: the report format, parsing, scoring and retries.

No third party imports, so it can be tested anywhere with plain unittest.
"""
import json
import re
import time

CATEGORIES = (
    "crash-loop",
    "out-of-memory",
    "bad-env-var",
    "missing-image-tag",
    "failing-health-check",
    "overload",
    "benign-noise",
)
FIXES = ("rollback", "restart", "none")
CONFIDENCE = ("low", "medium", "high")

# The correct action for faults 1 to 6 is a rollback; the false alarm needs no action.
EXPECTED_FIX = {name: "rollback" for name in CATEGORIES}
EXPECTED_FIX["benign-noise"] = "none"

READ_PREFIX = "readtools___"
RETRYABLE = ("ModelThrottledException", "TimeoutError")


class ReportError(ValueError):
    """The model's answer could not be used as a report."""


def parse_report(text):
    """Find the JSON object in an answer, check it, and return a clean report."""
    text = str(text)
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fenced:
        candidate = fenced.group(1)
    else:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise ReportError("no JSON object found in the answer")
        candidate = text[start : end + 1]
    try:
        data = json.loads(candidate)
    except ValueError as err:
        raise ReportError("the answer is not valid JSON: " + str(err)) from err
    if not isinstance(data, dict):
        raise ReportError("the report must be a JSON object")

    problems = []
    diagnosis = str(data.get("diagnosis", "")).strip().lower()
    if diagnosis not in CATEGORIES:
        problems.append("diagnosis must be one of: " + ", ".join(CATEGORIES))
    fix = str(data.get("proposed_fix", "")).strip().lower()
    if fix not in FIXES:
        problems.append("proposed_fix must be one of: " + ", ".join(FIXES))
    confidence = str(data.get("confidence", "")).strip().lower()
    if confidence not in CONFIDENCE:
        problems.append("confidence must be one of: " + ", ".join(CONFIDENCE))
    evidence = data.get("evidence")
    if not isinstance(evidence, list) or not 1 <= len(evidence) <= 6 or not all(isinstance(e, str) and e.strip() for e in evidence):
        problems.append("evidence must be a list of 1 to 6 non-empty strings")
    summary = str(data.get("summary", "")).strip()
    if not summary:
        problems.append("summary must not be empty")
    if problems:
        raise ReportError("; ".join(problems))
    return {
        "diagnosis": diagnosis,
        "evidence": [e.strip()[:300] for e in evidence],
        "proposed_fix": fix,
        "confidence": confidence,
        "summary": summary[:400],
    }


def score(report, fault):
    """Compare a clean report with the fault that the kit injected."""
    expected_fix = EXPECTED_FIX[fault]
    correct_diagnosis = report["diagnosis"] == fault
    correct_fix = report["proposed_fix"] == expected_fix
    return {
        "fault": fault,
        "diagnosis": report["diagnosis"],
        "correct_diagnosis": correct_diagnosis,
        "proposed_fix": report["proposed_fix"],
        "expected_fix": expected_fix,
        "correct_fix": correct_fix,
        "both_correct": correct_diagnosis and correct_fix,
    }


def read_tools_only(tools):
    """Keep only the read tools. The agent of this stage can never change anything."""
    return [tool for tool in tools if tool.tool_name.startswith(READ_PREFIX)]


def get_report(ask, question, repair_prompt=None):
    """Ask once, and ask once more if the answer cannot be used. Returns a clean report."""
    text = ask(question)
    try:
        return parse_report(text)
    except ReportError as err:
        retry = repair_prompt or "Your last answer could not be used: {reason}. Answer again with only the JSON object."
        return parse_report(ask(retry.format(reason=err)))


def retryable(err):
    return isinstance(err, TimeoutError) or type(err).__name__ in RETRYABLE


def call_with_retries(fn, waits=(5, 15), sleep=time.sleep):
    """Call fn. If it fails with a busy or timeout error, wait and try again."""
    attempts = len(waits) + 1
    for number in range(attempts):
        try:
            return fn()
        except Exception as err:  # noqa: BLE001
            if not retryable(err) or number == attempts - 1:
                raise
            sleep(waits[number])


def run_with_fallback(models, run_one, waits=(5, 15), sleep=time.sleep):
    """Try each model in turn. Returns (model used, result, notes about the failures)."""
    notes = []
    for name in models:
        try:
            return name, call_with_retries(lambda: run_one(name), waits=waits, sleep=sleep), notes
        except Exception as err:  # noqa: BLE001
            notes.append(name + ": " + type(err).__name__ + ": " + str(err)[:200])
    raise RuntimeError("all models failed: " + " | ".join(notes))

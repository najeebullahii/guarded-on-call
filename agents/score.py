"""Score one investigator report against the fault kit's answer key.

Usage:  python agents/score.py /tmp/report.json
Reads faultkit/.state/answer.txt (written by inject.sh), prints the verdict and appends one row
to agents/results.csv.
"""
import csv
import json
import os
import sys
import time

from report import CATEGORIES, parse_report, score

HERE = os.path.dirname(os.path.abspath(__file__))
ANSWER = os.path.join(HERE, "..", "faultkit", ".state", "answer.txt")
RESULTS = os.path.join(HERE, "results.csv")
COLUMNS = ["time", "fault", "model", "diagnosis", "correct_diagnosis", "proposed_fix", "expected_fix", "correct_fix", "both_correct", "seconds", "tools_used", "input_tokens", "output_tokens"]


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    with open(sys.argv[1], encoding="utf-8") as handle:
        data = json.load(handle)
    report = parse_report(json.dumps(data["report"]))
    meta = data.get("meta", {})
    try:
        with open(ANSWER, encoding="utf-8") as handle:
            fault = handle.read().strip()
    except FileNotFoundError:
        sys.exit("No answer key found. Run faultkit/inject.sh first.")
    if fault not in CATEGORIES:
        sys.exit("The answer key holds an unknown fault: " + fault)

    verdict = score(report, fault)
    print("Fault injected:   ", fault)
    print("Agent diagnosis:  ", verdict["diagnosis"], "(correct)" if verdict["correct_diagnosis"] else "(WRONG)")
    print("Agent proposed:   ", verdict["proposed_fix"], "(correct)" if verdict["correct_fix"] else "(WRONG, expected " + verdict["expected_fix"] + ")")
    print("Model:", meta.get("model"), "| seconds:", meta.get("seconds"), "| tools:", ", ".join(meta.get("tools_used") or []))
    print("Summary:", report["summary"])
    for line in report["evidence"]:
        print("  evidence:", line)

    new_file = not os.path.exists(RESULTS)
    with open(RESULTS, "a", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        if new_file:
            writer.writerow(COLUMNS)
        writer.writerow([
            time.strftime("%Y-%m-%d %H:%M:%S"), fault, meta.get("model"), verdict["diagnosis"], verdict["correct_diagnosis"],
            verdict["proposed_fix"], verdict["expected_fix"], verdict["correct_fix"], verdict["both_correct"],
            meta.get("seconds"), " ".join(meta.get("tools_used") or []), meta.get("input_tokens"), meta.get("output_tokens"),
        ])
    print("Row added to agents/results.csv")


if __name__ == "__main__":
    main()

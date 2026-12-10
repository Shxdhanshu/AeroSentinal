"""Run the whole pytest suite and write reports/TEST_REPORT.md from the real results.

    python tests/audit_report.py

Statuses come only from pytest's JUnit XML: a test that did not run cannot appear as passed.
Expected/actual values come from what each audit test recorded (record_property) during the run.
If reports/junit_before_fixes.xml exists, tests that failed there and pass now are listed as fixes.
"""
from __future__ import annotations

import platform
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import OrderedDict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "reports"
JUNIT = REPORTS / "junit.xml"
BEFORE = REPORTS / "junit_before_fixes.xml"
OUT = REPORTS / "TEST_REPORT.md"

# Root cause and fix for each failure found during the audit (written by the developer; the
# pass/fail columns next to them are read from the two JUnit files, not from this text).
FIX_NOTES = {
    "test_telemetry_rejects_out_of_order_times":
        "elapsed_seconds() treated any backwards step (10:00 -> 09:59) as midnight and added 24 h. Now only a "
        "jump back of more than 12 h counts as midnight; smaller steps raise ValueError (same rule as SessionClock).",
    "test_detection_output[Person in grey hoodie standing at the gate-expected2]":
        "Clothing colour after 'in' ('person in grey hoodie') skipped the grey->gray normalisation, so colour "
        "searches for 'gray' missed it. Both colour paths now normalise.",
    "test_two_lookalikes_in_one_frame_are_two_objects":
        "Two people with the same appearance in one frame were put on the same track (appearance link). Objects "
        "seen at the same time cannot be one object; a track already present in the frame is no longer reused.",
    "test_agent_single_time_question":
        "The rule-based agent only understood time ranges; 'What happened at 23:58?' got 'could not match'. A single "
        "time now searches 5 minutes either side (midnight-safe).",
}


def run_pytest() -> int:
    REPORTS.mkdir(exist_ok=True)
    cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={JUNIT}"]
    print("Running:", " ".join(cmd))
    return subprocess.call(cmd, cwd=ROOT)


def parse(path: Path) -> list[dict]:
    root = ET.parse(path).getroot()
    cases = []
    for tc in root.iter("testcase"):
        props = {p.get("name"): p.get("value") for p in tc.iter("property")}
        if tc.find("failure") is not None:
            status, node = "FAIL", tc.find("failure")
        elif tc.find("error") is not None:
            status, node = "ERROR", tc.find("error")
        elif tc.find("skipped") is not None:
            status, node = "SKIPPED", tc.find("skipped")
        else:
            status, node = "PASS", None
        message = (node.get("message") or "").strip() if node is not None else ""
        cases.append({"file": tc.get("classname", "").replace(".", "/") + ".py", "name": tc.get("name"),
                      "time": float(tc.get("time") or 0), "status": status, "message": message, **props})
    return cases


def cell(text: object, limit: int = 220) -> str:
    s = str(text).replace("|", "\\|").replace("\n", " ").strip()
    return s if len(s) <= limit else s[:limit - 1] + "…"


def totals(cases: list[dict]) -> dict[str, int]:
    out = {k: 0 for k in ("PASS", "FAIL", "ERROR", "SKIPPED")}
    for c in cases:
        out[c["status"]] += 1
    return out


def write_report(cases: list[dict], exit_code: int) -> None:
    t = totals(cases)
    icon = {"PASS": "✅ PASS", "FAIL": "❌ FAIL", "ERROR": "❌ ERROR", "SKIPPED": "⏭️ SKIPPED"}
    lines = [
        "# AeroSentinel test report", "",
        f"Generated {datetime.now().strftime('%Y-%m-%d %H:%M')} by `python tests/audit_report.py` · "
        f"Python {platform.python_version()} · {platform.system()}", "",
        "Every status below is read from pytest's JUnit XML for this run. Expected and actual values are the "
        "ones each audit test recorded while it ran.", "",
        "## Summary", "",
        "| Executed | Passed | Failed | Errors | Skipped | Duration | pytest exit code |",
        "|---|---|---|---|---|---|---|",
        f"| {len(cases)} | {t['PASS']} | {t['FAIL']} | {t['ERROR']} | {t['SKIPPED']} | "
        f"{sum(c['time'] for c in cases):.1f} s | {exit_code} |", "",
    ]

    if BEFORE.exists():
        before = {c["name"]: c for c in parse(BEFORE)}
        now = {c["name"]: c for c in cases}
        bt = totals(list(before.values()))
        lines += ["## Failures found by the audit and fixed", "",
                  f"First full run with the audit tests: {len(before)} executed, {bt['PASS']} passed, "
                  f"{bt['FAIL'] + bt['ERROR']} failed. Each failure was a real defect in the application code; "
                  "the tests were not changed to make them pass.", "",
                  "| Test | Before fix (recorded actual) | Root cause and fix | Now |", "|---|---|---|---|"]
        for name, c in before.items():
            if c["status"] in ("FAIL", "ERROR"):
                after = now.get(name, {}).get("status", "NOT RUN")
                lines.append(f"| `{cell(name, 90)}` | {cell(c.get('actual', c['message']), 120)} | "
                             f"{cell(FIX_NOTES.get(name, '-'), 400)} | {icon.get(after, after)} |")
        lines += ["", "Also fixed: `Database` now closes its SQLite connection when discarded; previously "
                  "connections dropped from the Streamlit cache (and in tests) leaked and raised ResourceWarning.", ""]

    audit = [c for c in cases if c.get("category")]
    groups: "OrderedDict[str, list[dict]]" = OrderedDict()
    for c in sorted(audit, key=lambda c: (c["category"].split(".")[0].zfill(3) if c["category"][0].isdigit()
                                         else "zzz", c["category"])):
        groups.setdefault(c["category"], []).append(c)
    lines += ["## Audit results by area", ""]
    for cat, items in groups.items():
        lines += [f"### {cat}", "", "| Test | Expected result | Actual result | Status |", "|---|---|---|---|"]
        for c in items:
            actual = c.get("actual", "")
            if c["status"] != "PASS" and c["message"]:
                actual = f"{actual} — {c['message']}"
            lines.append(f"| `{cell(c['name'], 80)}` | {cell(c.get('expected', ''))} | {cell(actual, 260)} | "
                         f"{icon[c['status']]} |")
        lines.append("")
    if (REPORTS / "e2e_session_transcript.md").exists() and any(c["category"].startswith("E2E") for c in audit):
        lines += ["The end-to-end session's agent answers and summary are in "
                  "[`e2e_session_transcript.md`](e2e_session_transcript.md), written by that test during this run.", ""]

    lines += ["## Full suite", "",
              "Tests outside the audit file check one behaviour each; their expected result is the assertion in "
              "the test, and the actual result is either 'assertions held' or pytest's failure message.", "",
              "| File | Test | Status | Actual result |", "|---|---|---|---|"]
    for c in cases:
        if c.get("category"):
            continue
        actual = "assertions held" if c["status"] == "PASS" else (c["message"] or c["status"].lower())
        lines.append(f"| {cell(c['file'], 60)} | `{cell(c['name'], 90)}` | {icon[c['status']]} | {cell(actual, 160)} |")
    lines.append("")
    OUT.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {OUT} ({len(cases)} tests: {t})")


def main() -> int:
    code = run_pytest()
    if not JUNIT.exists():
        print("pytest produced no results file; nothing to report.")
        return code or 1
    write_report(parse(JUNIT), code)
    return code


if __name__ == "__main__":
    sys.exit(main())

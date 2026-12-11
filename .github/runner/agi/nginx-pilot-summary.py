#!/usr/bin/env python3
"""Fail closed when baseline evidence is missing; never count deferred work as passed."""

import json
import os
from pathlib import Path


def summarize(steps, baseline):
    def step(name):
        value = steps.get(name, {})
        return value if isinstance(value, dict) else {}

    def output(name, key):
        value = step(name).get("outputs", {})
        return value.get(key, "") if isinstance(value, dict) else ""

    core_passed = sum(
        step(f"test{i}").get("outcome") == "success"
        and output(f"test{i}", "status") == "passed"
        for i in range(1, 6)
    )
    deferred = (step("test6").get("outcome") == "success"
                and output("test6", "status") == "skipped"
                and output("test6", "decision") in {
                    "newer_version_deferred", "baseline_failed", "baseline_install_failed"})
    success = (
        core_passed == 5 and deferred
        and step("install").get("outcome") == "success"
        and output("install", "install_status") == "success"
        and step("version").get("outcome") == "success"
        and output("version", "version") == baseline
        and output("test6", "decision") == "newer_version_deferred"
    )
    duration = 0
    for i in range(1, 7):
        value = str(output(f"test{i}", "duration"))
        if value.isascii() and value.isdigit() and len(value) <= 6:
            duration += int(value)
    return {
        "passed": core_passed,
        "failed": 5 - core_passed + int(not deferred),
        "skipped": int(deferred),
        "core_failed": 5 - core_passed,
        "duration": duration,
        "overall_status": "success" if success else "failure",
        "badge_status": "passing" if success else "failing",
    }


if __name__ == "__main__":
    result = summarize(json.loads(os.environ["STEPS_JSON"]), os.environ["BASELINE_VERSION"])
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output_file:
        for key, value in result.items():
            output_file.write(f"{key}={value}\n")
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(0 if result["overall_status"] == "success" else 1)

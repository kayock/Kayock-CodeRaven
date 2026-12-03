#!/usr/bin/env python3
"""Generate a machine-readable regression results JSON from a JUnit XML run."""
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def main(junit_path: str, out_path: str) -> None:
    tree = ET.parse(junit_path)
    root = tree.getroot()
    total = failures = errors = skipped = 0
    cases = []
    for tc in root.iter("testcase"):
        total += 1
        error = tc.find("error")
        failure = tc.find("failure")
        if error is not None:
            errors += 1
            status, node = "error", error
        elif failure is not None:
            failures += 1
            status, node = "failed", failure
        elif tc.find("skipped") is not None:
            skipped += 1
            continue
        else:
            continue
        cases.append({"test": f"{tc.get('classname')}::{tc.get('name')}",
                      "status": status, "message": (node.get("message") or "")[:500]})
    result = {
        "generated_by": "Kayock CodeRaven 1.1.11 qualification harness",
        "junit_source": str(junit_path),
        "totals": {
            "tests": total,
            "passed": total - failures - errors - skipped,
            "failures": failures,
            "errors": errors,
            "skipped": skipped,
        },
        "failed_tests": cases,
    }
    Path(out_path).write_text(json.dumps(result, indent=2))
    print(f"regression results: {result['totals']}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])

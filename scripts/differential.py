"""Compare the checked-in syntax fixtures with Node.js without executing them."""

import argparse
import json
import subprocess
from pathlib import Path

from parse_js import parse


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--node", default="node")
    args = cli.parse_args()
    fixture = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "syntax.json"
    cases = json.loads(fixture.read_text(encoding="utf-8"))
    version = subprocess.check_output([args.node, "--version"], text=True).strip()
    differences = []
    expected_differences = []
    for case in cases:
        mode = case["mode"]
        command = (
            [args.node, "--check", "--input-type=module"]
            if mode == "module"
            else [
                args.node,
                "-e",
                'new (require("node:vm").Script)(require("node:fs").readFileSync(0, "utf8"));',
            ]
        )
        reference = subprocess.run(
            command,
            input=case["source"].encode(),
            capture_output=True,
            timeout=5,
            check=False,
        )
        accepted = not parse(case["source"], mode=mode).diagnostics
        if accepted != (reference.returncode == 0) or accepted != case["valid"]:
            record = {
                "case": case["name"],
                "parse_js": accepted,
                "node": reference.returncode == 0,
                "expected": case["valid"],
            }
            if (
                case.get("node24_difference")
                and version.startswith("v24.")
                and accepted == case["valid"]
            ):
                expected_differences.append(record)
            else:
                differences.append(record)
    print(
        json.dumps(
            {
                "node_version": version,
                "cases": len(cases),
                "differences": differences,
                "expected_differences": expected_differences,
            }
        )
    )
    if differences:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

"""Measure parse acceptance against a local checkout of TC39 Test262."""

import json
import re
import subprocess
from argparse import ArgumentParser
from collections import Counter
from pathlib import Path

from parse_js import parse

_FRONTMATTER = re.compile(r"/\*---\s*(.*?)\s*---\*/", re.DOTALL)


def list_field(metadata: str, key: str) -> tuple[str, ...]:
    inline = re.search(rf"^{key}: *\[([^\]]*)\]", metadata, re.MULTILINE)
    if inline:
        return tuple(item.strip() for item in inline[1].split(",") if item.strip())
    block = re.search(rf"^{key}: *\n((?: *- .*\n)+)", metadata, re.MULTILINE)
    if block:
        return tuple(item.strip() for item in re.findall(r"^ *- (.*)$", block[1], re.MULTILINE))
    return ()


def main() -> None:
    cli = ArgumentParser(description=__doc__)
    cli.add_argument("checkout", type=Path)
    cli.add_argument("--output", type=Path)
    cli.add_argument("--include", action="append", default=[])
    cli.add_argument("--exclude-feature", action="append", default=[])
    args = cli.parse_args()
    base = args.checkout / "test" / "language"
    if not base.is_dir():
        cli.error("checkout must contain test/language")
    revision = subprocess.check_output(
        ["git", "-C", str(args.checkout), "rev-parse", "HEAD"],
        text=True,
    ).strip()
    grouped: dict[str, Counter[str]] = {}
    totals: Counter[str] = Counter()
    failures = []
    for path in sorted(base.rglob("*.js")):
        name = path.relative_to(base).as_posix()
        if args.include and not any(name.startswith(prefix) for prefix in args.include):
            continue
        group = name.split("/", 1)[0]
        counts = grouped.setdefault(group, Counter())

        if path.name.endswith("_FIXTURE.js"):
            counts["fixture"] += 1
            totals["fixture"] += 1
            continue
        source = path.read_bytes().decode("utf-8")
        metadata = _FRONTMATTER.search(source)
        if metadata is None:
            counts["no_metadata"] += 1
            totals["no_metadata"] += 1
            continue
        flags = list_field(metadata[1], "flags")
        features = list_field(metadata[1], "features")
        if set(features).intersection(args.exclude_feature):
            counts["excluded_feature"] += 1
            totals["excluded_feature"] += 1
            continue
        phase = re.search(r"^ +phase: *(\w+)", metadata[1], re.MULTILINE)
        reject = bool(phase and phase[1] in {"parse", "early"})
        if "module" in flags:
            variants = (("module", "", "module"),)
        elif "raw" in flags or "noStrict" in flags:
            variants = (("script", "", "script"),)
        elif "onlyStrict" in flags:
            variants = (("script", '"use strict";\n', "strict"),)
        else:
            variants = (("script", "", "script"), ("script", '"use strict";\n', "strict"))
        for mode, prefix, variant in variants:
            result = parse(prefix + source, mode=mode, filename=name)
            diagnostics = result.diagnostics
            if any(item.phase == "limit" for item in diagnostics):
                outcome = "limit"
            elif reject and not diagnostics:
                outcome = "unexpected_accept"
            elif not reject and diagnostics:
                outcome = "unexpected_reject"
            else:
                outcome = "pass_negative" if reject else "pass_positive"
            counts[outcome] += 1
            totals[outcome] += 1
            if not outcome.startswith("pass_"):
                failures.append(
                    {
                        "path": name,
                        "variant": variant,
                        "outcome": outcome,
                        "features": features,
                        "diagnostic": diagnostics[0].message if diagnostics else None,
                    }
                )
    report = {
        "revision": revision,
        "include": args.include,
        "excluded_features": args.exclude_feature,
        "totals": dict(totals),
        "groups": grouped,
        "failures": failures,
    }
    if args.output:
        args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(json.dumps({"revision": revision, "totals": totals}, sort_keys=True))


if __name__ == "__main__":
    main()

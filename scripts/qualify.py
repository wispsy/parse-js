"""Verify identity, contents and installed behavior of release artifacts."""

import hashlib
import json
import subprocess
import sys
import tomllib
from argparse import ArgumentParser
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]

_INSTALLED = """
from importlib.metadata import distribution

from parse_js import tokenize, parse_module

package = distribution("parse-js")
assert package.version == {version!r}
assert not package.requires
assert package.locate_file("parse_js/py.typed").is_file()
assert parse_module("export const π = obj?.name;").body[0].type == "ExportNamedDeclaration"
assert tokenize("/abc/gi")[0].kind == "regexp"
"""


def main() -> None:
    cli = ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--tag")
    cli.add_argument("--receipt", type=Path)
    args = cli.parse_args()
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    version = project["version"]
    if args.tag is not None and args.tag != f"v{version}":
        cli.error("release tag must match the project version")
    directory = args.directory.resolve()
    expected = {
        f"parse_js-{version}-py3-none-any.whl",
        f"parse_js-{version}.tar.gz",
    }
    artifacts = sorted(path for path in directory.iterdir() if path.name != ".gitignore")
    if {path.name for path in artifacts} != expected:
        cli.error("expected exactly the project's wheel and source distribution")
    records = []
    for artifact in artifacts:
        with TemporaryDirectory() as temporary:
            outside = Path(temporary)
            environment = outside / "env"
            subprocess.run(
                ["uv", "venv", str(environment), "--python", sys.executable],
                check=True,
                cwd=outside,
            )
            python = environment / (
                "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
            )
            subprocess.run(
                ["uv", "pip", "install", "--python", str(python), str(artifact)],
                check=True,
                cwd=outside,
            )
            subprocess.run(
                [str(python), "-I", "-c", _INSTALLED.format(version=version)],
                check=True,
                cwd=outside,
            )
            subprocess.run(
                [str(python), "-I", "-m", "unittest", "discover", "-s", str(ROOT / "tests"), "-q"],
                check=True,
                cwd=outside,
            )
            subprocess.run(["uv", "pip", "check", "--python", str(python)], check=True, cwd=outside)
        records.append(
            {"file": artifact.name, "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest()}
        )
    receipt = (
        json.dumps(
            {"version": version, "python": sys.version.split()[0], "artifacts": records}, indent=2
        )
        + "\n"
    )
    if args.receipt is not None:
        args.receipt.write_text(receipt, encoding="utf-8")
    print(receipt, end="")


if __name__ == "__main__":
    main()

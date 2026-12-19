import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

from . import TOOL_NAME
from .errors import FSFToolError
from .pipeline import analyze, slice_only, verify_only, _load
from .serialization import issues_to_dict


def build_parser():
    parser = argparse.ArgumentParser(prog=TOOL_NAME)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, description in (
        ("slice", "Generate and compile a Java slice for each scenario"),
        ("verify", "Verify the original Java method"),
        ("validate-fsf", "Validate the specification and input partition"),
        ("analyze", "Slice and verify the original and sliced methods"),
    ):
        command = commands.add_parser(name, help=description)
        command.add_argument("--java", type=Path, required=True)
        command.add_argument("--fsf", type=Path, required=True, help="FSF YAML or .fsf.txt file")
        if name in ("slice", "analyze"):
            command.add_argument("--output", type=Path, required=True)
        if name == "analyze":
            command.add_argument(
                "--force", action="store_true", help="Record invalid specifications as inconclusive"
            )

    batch = commands.add_parser(
        "corpus", help="Process trusted Java and .fsf.txt pairs with JDK 26"
    )
    source = batch.add_mutually_exclusive_group(required=True)
    source.add_argument("--dataset", type=Path)
    source.add_argument("--java", type=Path)
    batch.add_argument("--fsf", type=Path, help="Text specification for --java")
    batch.add_argument("--output", type=Path, required=True)
    batch.add_argument("--workers", type=int, default=8)
    batch.add_argument("--repeats", type=int, default=10)
    batch.add_argument(
        "--paths-only",
        action="store_true",
        help="Use generated verification paths without auxiliary queries and extra probes",
    )
    batch.add_argument("--slice-only", action="store_true", help="Only generate and compile slices")
    return parser


def main(argv=None):
    params = sys.argv[1:] if argv is None else argv
    args = build_parser().parse_args(params)
    try:
        if args.command == "corpus":
            if os.environ.get("PYTHONHASHSEED") != "0":
                return subprocess.call(
                    [sys.executable, "-B", "-m", "fsf_tool", *params],
                    env={**os.environ, "PYTHONHASHSEED": "0"},
                )
            from .corpus import run

            run(args)
            return 0
        if args.command == "validate-fsf":
            _, _, validation = _load(args.java, args.fsf)
            result = dict(
                valid=validation.valid,
                input_partition=validation.input_partition,
                issues=issues_to_dict(validation.issues),
            )
            ok = validation.valid
        elif args.command == "slice":
            result = slice_only(args.java, args.fsf, args.output)
            ok = all(r["compile_ok"] is not False for r in result)
        elif args.command == "verify":
            result = verify_only(args.java, args.fsf)
            ok = True
        else:
            analysis = analyze(args.java, args.fsf, args.output, force=args.force)
            result = {"analysis": str(args.output / "analysis.json")}
            ok = analysis.get("original_compilation", {}).get("ok") is not False and all(
                r["compile_ok"] is not False for r in analysis["slices"].values()
            )
        print(json.dumps(result, indent=2))
        return 0 if ok else 2
    except (FSFToolError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

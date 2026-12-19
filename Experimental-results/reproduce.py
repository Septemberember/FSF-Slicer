import argparse
import gzip
import json
import os
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

import export_run as ex
import verify_baselines as audit
from verify_records import DOMAIN, JS, S4, unpack

RESULTS = Path(__file__).resolve().parent
REPO = RESULTS.parent
TOOL = REPO / "Tool"
DATA = REPO / "FSF-Slicer-Dataset"


def launch(*args, cwd=REPO, output=None):
    env = dict(os.environ, PYTHONHASHSEED="0", PYTHONDONTWRITEBYTECODE="1")
    command = [sys.executable, "-B", *map(str, args)]
    print("Running", str(args[0]), flush=True)
    if output:
        with output.open("x", encoding="utf-8") as stream:
            subprocess.run(command, cwd=cwd, env=env, stdout=stream, check=True)
    else:
        subprocess.run(command, cwd=cwd, env=env, check=True)


def read_output(p):
    return gzip.decompress(p.read_bytes()) if p.suffix == ".gz" else p.read_bytes()


def compare(a, b):
    ex.check(read_output(a) == read_output(b), (a.name, b.name))


def summary(folder, base):
    tasks = {r["task_id"]: r for r in ex.csv_rows(folder / "task_manifest.csv")}
    static = {r["task_id"]: r for r in ex.csv_rows(base / "tasks.csv")}
    dynamic = {r["task_id"]: r for r in ex.csv_rows(base / "current_inputs.csv")}
    verdicts = {r["task_id"]: r for r in ex.read_lines(folder / "verdicts.jsonl")}
    pairs = defaultdict(dict)
    for row in ex.read_lines(folder / "timing_raw.jsonl"):
        pairs[row["task_id"]][row["repeat"]] = row
    result = audit.summarize(tasks, static, dynamic, verdicts, pairs)
    groups = defaultdict(dict)
    for t, row in tasks.items():
        groups[row["category"]][t] = row
    result["categories"] = {
        name: audit.summarize(g, static, dynamic, verdicts, pairs) for name, g in groups.items()
    }
    return result


def run(args):
    base = args.out.resolve()
    base.mkdir(parents=True, exist_ok=False)
    study = base / "study"
    data = base / "tables"
    work = base / "fsf"
    domains = work / "domains"
    baselines = base / "baselines"
    workers = args.workers
    launch(RESULTS / "verify_baselines.py", "--by-category", output=base / "reference.json")
    reference = json.loads((base / "reference.json").read_bytes())
    engine = ["-m", "fsf_tool", "corpus", "--dataset", DATA, "--workers", workers]
    extra = [] if args.search else ["--seeds", DOMAIN / "witnesses.jsonl"]
    if args.measure:
        launch(
            TOOL / "run.py",
            "--dataset",
            DATA,
            "--output",
            work,
            "--workers",
            workers,
            "--repeats",
            audit.REPEATS,
            *extra,
        )
        study = work / "study"
    else:
        unpack(RESULTS / "run_evidence.zip", study)
        fresh = base / "construction"
        launch(*engine, "--output", fresh, "--slice-only", cwd=TOOL)
        first = ex.read_lines(study / "build/tasks.jsonl")
        second = ex.read_lines(fresh / "build/tasks.jsonl")
        for a, b in zip(first, second, strict=True):
            ex.check(
                all(
                    a[x] == b[x]
                    for x in (
                        "program_id",
                        "scenario_id",
                        "original_sha256",
                        "raw_fsf_sha256",
                        "slice_sha256",
                        "state",
                        "original_metrics",
                        "slice_metrics",
                    )
                ),
                a["program_id"],
            )
        launch(TOOL / "run.py", "--study", study, "--dataset", DATA, "--output", work, *extra)
    old = {x["run_task"]: x for x in ex.csv_rows(DOMAIN / "checks.csv")}
    for row in ex.csv_rows(domains / "checks.csv"):
        ref = old.pop(row["run_task"])
        ex.check(
            all(
                row[k] == ref[k]
                for k in (
                    "original_sha256",
                    "slice_sha256",
                    "status",
                    "minimum_radius",
                    "original_method",
                    "slice_method",
                )
            ),
            row["run_task"],
        )
    ex.check(not old, "Missing extended checks")
    full = {x["run_task"]: x for x in ex.csv_rows(DOMAIN / "full_range.csv")}
    for row in ex.csv_rows(domains / "full_range.csv"):
        ref = full.pop(row["run_task"])
        ex.check(all(ref[k] == row[k] for k in ref if not k.endswith("_detail")), row["run_task"])
    ex.check(not full, "Missing full-range tasks")
    if not (args.measure or args.search):
        for name in ("inputs.csv", "results.jsonl"):
            compare(work / name, DOMAIN / name)
        for name in ("checks.csv", "observations.csv", "witnesses.jsonl"):
            compare(domains / name, DOMAIN / name)
    if args.retrace:
        launch(
            S4 / "validation/retrace.py",
            "--out",
            base / "traces",
            "--java8-home",
            args.java8_home,
            "--workers",
            workers,
        )
    launch(RESULTS / "run_baselines.py", "--study", study, "--out", baselines, "--domains", domains)
    launch(
        RESULTS / "export_run.py",
        "--study",
        study,
        "--out",
        data,
        "--baselines",
        baselines,
        "--domains",
        domains,
    )
    if not args.measure:
        for name in (
            "timing_raw.jsonl",
            "task_manifest.csv",
            "program_manifest.csv",
            "verdicts.jsonl",
            "clock_routes.csv.gz",
        ):
            compare(data / name, RESULTS / name)
        for ref in (JS / "tasks.csv", S4 / "current_inputs.csv", S4 / "observations.csv.gz"):
            compare(baselines / ref.name, ref)
    actual = summary(data, baselines)
    if not args.measure:
        for key, part in actual.items():
            if key != "categories":
                ex.check(reference[key] == part, key)
                continue
            for name, group in part.items():
                ex.check(group == reference[key][name], name)
    (base / "summary.json").write_text(json.dumps(actual, indent=2) + "\n")
    launch(
        S4 / "validation/fresh_inputs.py",
        "--study",
        study,
        "--baselines",
        baselines,
        "--out",
        base / "additional",
    )
    if not args.measure:
        for name in ("fresh_observations.csv.gz", "fresh_summary.json"):
            compare(base / "additional" / name, S4 / "validation" / name)
    replay = base / "jvm"
    unpack(RESULTS / "Independent-JVM-Verification/jvm_replay.zip", replay)
    launch(
        replay / "replay.py",
        "--repo",
        REPO,
        "--mode",
        "both",
        "--build",
        study / "build",
        "--workers",
        min(workers, 4),
        "--out",
        base / "jvm-results",
    )
    examples = RESULTS / "Examples"
    generated = base / "examples"
    launch(examples / "reproduce.py", "--out", generated)
    for src, ref in (
        ("verdicts.csv", "table1.csv"),
        ("witnesses.csv", "witnesses.csv"),
        ("jvm.csv", "jvm.csv.gz"),
        ("sample-inputs.csv", "sample-inputs.csv"),
    ):
        compare(generated / "table1" / src, examples / ref)
    print("Run complete", base / "summary.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--measure", action="store_true")
    parser.add_argument("--retrace", action="store_true")
    parser.add_argument("--search", action="store_true")
    parser.add_argument("--java8-home", type=Path, default=os.getenv("JAVA8_HOME"))
    args = parser.parse_args()
    if args.workers < 1 or (args.retrace and not args.java8_home):
        parser.error("Use positive workers and provide JAVA8_HOME for trace generation.")
    if args.retrace:
        jar = (
            Path(os.environ.get("SLICER4J_JAR", S4 / "runtime/slicer4j-jar-with-dependencies.jar"))
            .expanduser()
            .resolve()
        )
        if not jar.is_file():
            parser.error("Set SLICER4J_JAR to the Slicer4J JAR with dependencies.")
        os.environ["SLICER4J_JAR"] = str(jar)
    if args.java8_home:
        args.java8_home = args.java8_home.resolve()
    run(args)

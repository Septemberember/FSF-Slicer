import argparse
import csv
import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

from verify_inputs import verify

HERE = Path(__file__).resolve().parent


def invoke(*args):
    env = dict(os.environ, PYTHONHASHSEED="0", PYTHONDONTWRITEBYTECODE="1")
    subprocess.run([sys.executable, "-B", *map(str, args)], cwd=HERE, env=env, check=True)


def combined(study, domains):
    path = domains / "checks.csv"
    if path.exists():
        with path.open(encoding="utf-8", newline="") as f:
            expanded = {r["run_task"]: r for r in csv.DictReader(f)}
    else:
        expanded = {}
    plan = json.loads((study / "plan.json").read_bytes())
    protocol = json.loads((study / "runs/protocol.json").read_bytes())
    if json.loads((study / "runs/finish.json").read_bytes())["failures"]:
        raise ValueError("Incomplete paired verification")
    for job in plan:
        tag = job["task"]
        trials = [
            json.loads(line)
            for line in (study / "runs" / tag / "pairs.jsonl").read_bytes().splitlines()
        ]
        if [v["repeat"] for v in trials] != list(range(1, protocol["repeats"] + 1)):
            raise ValueError(tag)
        extra = expanded.pop(tag, None)
        if (extra is not None) != (job["backend"] == "empty"):
            raise ValueError(tag)
        result = dict(
            task=tag, program=job["program"], scenario=job["scenario"], backend=job["backend"]
        )
        for side in ("original", "slice"):
            for label in ("soundness", "completeness"):
                outcomes = {v[side][label] for v in trials}
                result[side + "_" + label] = (
                    next(iter(outcomes)) if len(outcomes) == 1 else "unstable"
                )
            if extra and any(v[side]["source_sha256"] != extra[side + "_sha256"] for v in trials):
                raise ValueError(tag)
        definite = all(
            result[side + "_" + key] in values
            for side in ("original", "slice")
            for key, values in (
                ("soundness", ("sound", "unsound")),
                ("completeness", ("complete", "incomplete")),
            )
        )
        equal = all(
            result["original_" + k] == result["slice_" + k] for k in ("soundness", "completeness")
        )
        result["bounded_definite"] = definite
        result["bounded_agreement"] = equal if definite else None
        if extra:
            if extra["program"] != job["program"] or extra["scenario"] != job["scenario"] or definite:
                raise ValueError(tag)
            result["scope"] = "Java int"
            result["evidence"] = extra["status"]
            result["method"] = extra["original_method"]
            result["minimum_radius"] = int(extra["minimum_radius"])
        else:
            result["scope"] = "configured"
            result["evidence"] = (
                ("definite_agreement" if equal else "definite_disagreement")
                if definite
                else "inconclusive"
            )
            result["method"] = job["backend"]
            result["minimum_radius"] = None
        yield result
    if expanded:
        raise ValueError("Unknown follow-up tasks")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", type=Path, default=HERE.parent / "FSF-Slicer-Dataset")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--study", type=Path)
    parser.add_argument("--seeds", type=Path)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--repeats", type=int, default=10)
    parser.add_argument("--paths-only", action="store_true")
    args = parser.parse_args()
    if args.paths_only and args.study:
        parser.error("The validation mode is fixed for a saved study.")
    folder = args.output.resolve()
    data = args.dataset.resolve()
    if folder.is_relative_to(data) or args.workers < 1 or args.repeats < 1:
        parser.error("Select a new output directory outside the dataset and positive run counts.")
    folder.mkdir(exist_ok=False, parents=True)
    if args.study:
        study = args.study.resolve()
    else:
        study = folder / "study"
        invoke(
            "-m",
            "fsf_tool",
            "corpus",
            "--dataset",
            data,
            "--output",
            study,
            "--workers",
            args.workers,
            "--repeats",
            args.repeats,
            *(["--paths-only"] if args.paths_only else []),
        )
    common = ["--dataset", data, "--study", study]
    invoke(HERE / "verify_partition.py", *common, "--out", folder / "partition")
    seeds = ["--seeds", args.seeds.resolve()] if args.seeds else []
    invoke(HERE / "verify_domains.py", *common, "--out", folder / "domains", *seeds)
    invoke(
        HERE / "check_full_range.py",
        *common,
        "--out",
        folder / "domains/full_range.csv",
        "--workers",
        min(args.workers, 4),
    )
    examples = verify(data, study, folder / "domains", folder / "inputs.csv")
    results = list(combined(study, folder / "domains"))
    for result in results:
        r = examples.pop(result["task"])
        if r["scope"] != result["scope"] or r["program"] != result["program"]:
            raise ValueError(result["task"])
        result["input"] = json.loads(r["input"])
        result["input_satisfies_T"] = r["T"] == "true"
        result["same_observation"] = r["same_observation"] == "true"
    if examples:
        raise ValueError("Unmapped input evidence")
    (folder / "results.jsonl").write_text(
        "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in results), encoding="utf-8"
    )
    print(len(results), "tasks", dict(Counter(r["evidence"] for r in results)))


if __name__ == "__main__":
    main()

"""Recount Java sources, verify recorded pairs and summarize a current-tool run."""
import argparse
import hashlib
import json
import sys
import zipfile
from collections import Counter, defaultdict
from dataclasses import asdict
from pathlib import Path
from statistics import fmean

import yaml

HERE = Path(__file__).resolve().parent
RECORDS_SHA256 = "a7f9c6647a114526b14b93672b623809bb3f8f8a873855617f0866d34536334f"
SUMMARY_SHA256 = "5f0c7530f35ea58e6d61a188f7e0805e0cb56b73fe871ca5deb9ac7b91435b20"
ROOT = HERE.parents[1]
DATA = ROOT / "FSF-Slicer-Dataset"
TOOL = ROOT / "Tool"
sys.path.insert(0, str(TOOL))
from fsf_tool.benchmark import cluster_interval, summarize_paired_rows
from fsf_tool.dataset import read_text_scenarios
from fsf_tool.slicer import metrics_for_source


def check(condition, label):
    if not condition:
        raise ValueError(f"Inconsistent records for {label}")


def sha(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def read(file):
    return json.loads(file.read_bytes())


def lines(file):
    return list(map(json.loads, file.read_bytes().splitlines()))


def counts(file, method):
    return asdict(metrics_for_source(file.read_bytes().decode("utf-8-sig"), method))


def verify_pairs(folder, build, runs, total):
    key = build["program_id"], build["scenario_id"]
    check(0 <= len(runs) <= total, key)
    for rep, row in enumerate(runs, 1):
        order = ["original", "slice"]
        if (rep + int(key[1][1:])) % 2:
            order.reverse()
        check((row["program_id"], row["scenario_id"]) == key and row["repeat"] == rep
              and row["task_id"] == key[0] and row["category"] == build["category"]
              and row["order"] == order and row["seed"] == 0, (key, rep))
        check(row["slice_total_ms"] == row["construction_ms"] + row["slice_verify_ms"]
              and row["construction_ms"] >= row["graph_ms"] >= 0, (key, rep, "timing"))
        for name, n in build["original_metrics"].items():
            check(row[name + "_ratio"] == (build["slice_metrics"][name] / n if n else None), key)
        if rep == 1:
            for side in order:
                result = read(folder / (side + ".json"))
                check(result["scenario_id"] == key[1] and result["coverage"] == row[side + "_coverage"]
                      and len(result["paths"]) == row[side + "_paths"], (key, side))
                for prop in ("soundness", "completeness"):
                    check(result[prop]["status"] == row[side + "_" + prop], (key, side, prop))
                for phase, ms in result["phase_ms"].items():
                    check(ms == row[f"{side}_{phase}_ms"], (key, side, phase))


def summarize(root):
    inputs, output = root / "inputs", root / "primary"
    inventory = inputs / "inventory.json"
    programs = read(inventory)
    names = {p.relative_to(DATA).as_posix() for p in DATA.rglob("*.java")}
    check(len(names) == len(programs) and names == {p["program"] for p in programs}, "programs")
    engine = {p.name: sha(p) for p in (TOOL / "fsf_tool").glob("*.py")}
    previous = None
    for stage in ("build", "measure"):
        protocol = read(output / (stage + "-protocol.json"))
        check(protocol["inventory_sha256"] == sha(inventory)
              and protocol["engine_sha256"] == engine, stage)
        if previous:
            check(previous["tool_version"] == protocol["tool_version"], "tool version")
        previous = protocol
    repeats = protocol["repeats"]
    jobs = lines(output / "measure-jobs.jsonl")
    statuses = {(r["program_id"], r["scenario_id"]): r["status"] for r in jobs}
    check(len(statuses) == len(jobs) == protocol["jobs"], "measurement jobs")
    groups = defaultdict(list)
    for entry in programs:
        name = entry["program"]
        java = DATA / name
        raw = java.with_suffix(".fsf.txt")
        check(sha(java) == entry["java_sha256"] and sha(raw) == entry["raw_sha256"], name)
        check([asdict(r) for r in read_text_scenarios(raw)] == entry["scenarios"], name)
        folder = output / Path(name).with_suffix("").as_posix()
        builds = read(folder / "build.json")
        check([r["scenario_id"] for r in builds] == [f"T{r['index']}" for r in entry["scenarios"]], name)
        method = None
        if "fsf" in entry:
            spec = inputs / entry["fsf"]
            check(sha(spec) == entry["fsf_sha256"], name)
            parsed = yaml.safe_load(spec.read_bytes())
            method = parsed["method"]
            config = parsed["analysis"]
            check(config["default_int_min"] == -500 and config["default_int_max"] == 500
                  and config["solver_budget_ms"] == 10000 and config["random_seed"] == 0, name)
        for build in builds:
            sid = build["scenario_id"]
            check(build["program_id"] == name and build["category"] == entry["category"], (name, sid))
            if "projected_fsf_sha256" in build:
                check(sha(folder / "projected.fsf.yaml") == build["projected_fsf_sha256"], name)
            runs = []
            if build["state"] == "compiled":
                check(method is not None, (name, sid, "method"))
                sliced = folder / "slices" / sid / java.name
                check(sha(sliced) == build["slice_sha256"] and counts(java, method) == build["original_metrics"]
                      and counts(sliced, method) == build["slice_metrics"], (name, sid, "source"))
                runs = lines(folder / sid / "runs.jsonl")
                status = statuses.pop((name, sid))
                check(status != "completed" or len(runs) == repeats, (name, sid, status))
                verify_pairs(folder / sid, build, runs, repeats)
            for group in ("overall", entry["category"]):
                groups[group].append((build, runs))
    check(not statuses, "extra jobs")
    return {"version": protocol["tool_version"], "environment": protocol["environment"],
            "repeats": repeats, "measurement_status": dict(Counter(r["status"] for r in jobs)),
            "groups": {k: aggregate(v, repeats) for k, v in groups.items()}}


def aggregate(records, repeats):
    builds = [b for b, _ in records]
    complete = [runs for _, runs in records if len(runs) == repeats]
    ratios = [{"program_id": rows[0]["program_id"],
               "saving_ms": fmean(r["original_verify_ms"] - r["slice_total_ms"] for r in rows),
               "ratio": fmean(r["slice_total_ms"] for r in rows) / fmean(r["original_verify_ms"] for r in rows)}
              for rows in complete]
    summary = summarize_paired_rows([r for rows in complete for r in rows], repeats)["overall"]
    first = summarize_paired_rows([rows[0] for _, rows in records if rows], 1)["overall"]
    return {
        "programs": len({b["program_id"] for b in builds}), "scenarios": len(builds),
        "build": dict(Counter(b["state"] for b in builds)),
        "paired_runs": sum(len(rows) for _, rows in records),
        "fully_timed_programs": summary["programs"], "fully_timed_scenarios": len(complete),
        "size": summary["size"], "timing": {k: v for k, v in summary["timing"].items()
            if k in ("dynamic_execution", "path_derivation", "smt_solving", "independent_construction_and_verification")},
        "faster_scenarios": sum(x["ratio"] < 1 for x in ratios),
        "time_ratio_program_bootstrap": cluster_interval(ratios, "ratio", seed=0, draws=2000),
        "saving_ms_program_bootstrap": cluster_interval(ratios, "saving_ms", seed=0, draws=2000),
        "first_pair_matches_over_inventory": first["judgments"]["both_match"] / len(builds),
        "stable_matches_over_inventory": summary["judgments"]["both_match"] / len(builds),
        "first_pair_scenarios": first["tasks"], "first_pair": first["judgments"],
        "all_repetitions": summary["judgments"],
    }


def rounded(value):
    if isinstance(value, dict):
        return {k: rounded(v) for k, v in value.items()}
    if isinstance(value, list):
        return [rounded(v) for v in value]
    return round(value, 8) if isinstance(value, float) else value


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, help="Summarize a fresh directory containing inputs/ and primary/")
    parser.add_argument("--json", action="store_true", help="Print the complete summary for the saved run")
    args = parser.parse_args()
    if args.run:
        actual = rounded(summarize(args.run))
    else:
        saved = HERE / "records.zip"
        check(sha(saved) == RECORDS_SHA256, "records.zip SHA-256")
        with zipfile.ZipFile(saved) as archive:
            actual = rounded(summarize(zipfile.Path(archive)))
        encoded = json.dumps(actual, sort_keys=True, separators=(",", ":")).encode("utf-8")
        check(hashlib.sha256(encoded).hexdigest() == SUMMARY_SHA256, "recomputed summary")
    if args.run or args.json:
        print(json.dumps(actual, indent=2))
    else:
        overall = actual["groups"]["overall"]
        stable = overall["all_repetitions"]["both_match"]
        print(f"Verified {overall['programs']} programs, {overall['scenarios']} scenarios "
              f"and {overall['paired_runs']} recorded pairs.")
        print(f"Stable, matching definite judgments in {stable} of "
              f"{overall['fully_timed_scenarios']} scenarios over {actual['repeats']} repetitions.")

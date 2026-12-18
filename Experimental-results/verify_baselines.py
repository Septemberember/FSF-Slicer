import argparse
import csv
import gzip
import hashlib
import json
import math
import random
from collections import Counter, defaultdict
from pathlib import Path
from statistics import fmean, variance
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parent
CONFIG = json.loads((ROOT / "run_config.json").read_text(encoding="utf-8"))
METRICS = ("loc", "executable_statements", "cyclomatic_complexity")


def check(ok, label):
    if not ok:
        raise ValueError(label)


def records(name):
    path = ROOT / name
    reader = gzip.open if name.endswith(".gz") else open
    with reader(path, "rt", encoding="utf-8", newline="") as stream:
        yield from (map(json.loads, stream) if name.endswith(".jsonl") else csv.DictReader(stream))


def index(name, key="task_id"):
    rows = {}
    for row in records(name):
        check(row[key] not in rows, (name, row[key]))
        rows[row[key]] = row
    return rows


def retention(tasks, rows, prefix):
    result = {}
    for metric in METRICS:
        ratios = []
        for task, row in rows.items():
            original = int(tasks[task]["original_" + metric])
            value = row[prefix + metric]
            if value != "" and original:
                ratios.append(int(value) / original)
        result[metric] = dict(n=len(ratios), percent=100 * fmean(ratios) if ratios else None)
    return result


def trials_by_task(tasks, verdicts):
    config = CONFIG["timing"]
    pairs = defaultdict(dict)
    routes = {}
    for row in records("timing_raw.jsonl"):
        t, i = row["task_id"], row["repeat"]
        check(row["run_task"] == tasks[t]["run_task"] and i not in pairs[t], (t, i))
        check(
            math.isclose(row["slice_total_ms"], row["construction_ms"] + row["slice_verify_ms"]), (t, i)
        )
        check(row["rq3_definite_pair"] == verdicts[t]["definite"], (t, i))
        pairs[t][i] = row
        for side in ("original", "slice"):
            routes[row["run_task"], i, side] = row
    for clock in records("clock_routes.csv.gz"):
        side = clock["side"]
        key = clock["task"], int(clock["iteration"]), side
        row = routes.pop(key)
        parts = {
            k: math.fsum(float(clock[f]) for f in fields)
            for k, fields in config["phase_columns"].items()
        }
        for phase in ("dynamic", "path_derivation", "smt"):
            check(math.isclose(parts[phase], row[f"{side}_{phase}_ms"], abs_tol=1e-8), (key, phase))
        check(math.isclose(sum(parts.values()), row[side + "_total_ms"], abs_tol=1e-8), key)
        construction = row["construction_ms"] if side == "slice" else 0
        check(math.isclose(parts["construction"], construction, abs_tol=1e-8), key)
    check(not routes and tasks.keys() == pairs.keys(), "Timing coverage")
    expected = set(range(1, config["repeats"] + 1))
    for task, trials in pairs.items():
        check(trials.keys() == expected, task)
    return pairs


def timings(tasks, pairs):
    result = {}
    for phase in ("dynamic", "path_derivation", "smt", "total"):
        means = {
            t: [fmean(x[f"{s}_{phase}_ms"] for x in pairs[t].values()) for s in ("original", "slice")]
            for t in tasks
        }
        ratios = [b / a for a, b in means.values() if a]
        result[phase] = dict(
            n=len(ratios),
            ratio=fmean(ratios) if ratios else None,
            original_ms=fmean(a for a, b in means.values()),
            slice_ms=fmean(b for a, b in means.values()),
        )
        for side in ("original", "slice"):
            key = f"{side}_{phase}_ms"
            pooled = fmean(variance(row[key] for row in pairs[t].values()) for t in tasks)
            result[phase][side + "_pooled_sd_ms"] = math.sqrt(pooled)
    result["construction_ms"] = fmean(x["construction_ms"] for t in tasks for x in pairs[t].values())
    result["faster_tasks"] = sum(b < a for a, b in means.values())
    settings = CONFIG["aggregation"]["bootstrap"]
    groups = defaultdict(list)
    for t, (a, b) in means.items():
        groups[tasks[t][settings["cluster"]]].append((a - b, b / a))
    units = [(len(g), sum(a for a, b in g), sum(b for a, b in g)) for g in groups.values()]
    rng = random.Random(settings["seed"])
    savings, ratios = [], []
    for _ in range(settings["draws"]):
        n, delta, ratio = map(sum, zip(*(rng.choice(units) for _ in units)))
        savings.append(delta / n)
        ratios.append(ratio / n)
    for name, series in (("saving_ms_ci95", savings), ("total_ratio_ci95", ratios)):
        series.sort()
        result[name] = [series[i] for i in settings["sorted_indices"]]
    return result


def replay(tasks, static, dynamic):
    path = "FSF-Slicer-Baseline/slicer4j-inputs/frozen-inputs.jsonl"
    check(
        hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == CONFIG["Slicer4J"]["input_sha256"],
        path,
    )
    frozen = index(path)
    check(frozen.keys() == {t["baseline_task"] for t in tasks.values()}, "Frozen inputs")
    counts = defaultdict(Counter)
    for row in records("FSF-Slicer-Baseline/observations.csv.gz"):
        c = counts[row["run_task"]]
        if row["original"]:
            c["tested"] += 1
            for name in ("fsf", "javaslicer", "javaslicer_extended", "slicer4j_repaired"):
                check(bool(row[name]), (row["run_task"], name))
                c[name] += row["original"] != row[name]
        if row["primary_slicer4j_encoded"]:
            c["primary"] += 1
            group = row["source"].split(".")[0]
            c[group] += row["primary_original_encoded"] != row["primary_slicer4j_encoded"]
    for t, row in tasks.items():
        s, d, c = static[t], dynamic[t], counts[row["run_task"]]
        for group in ("training", "holdout"):
            check(len(frozen[row["baseline_task"]][group + "_values"]) == int(d[group]), t)
            check(c[group] == int(d["Slicer4J_" + group + "_mismatches"] or 0), t)
        check(c["primary"] == int(d["tested"]), t)
        check(c["training"] + c["holdout"] == int(d["Slicer4J_mismatches"] or 0), t)
        check(
            c["tested"]
            == int(d["repaired_tested"])
            == int(s["default_tested"])
            == int(s["extended_tested"]),
            t,
        )
        check(c["fsf"] == int(d["fsf_differences"] or 0), t)
        check(c["javaslicer"] == int(s["default_differences"] or 0), t)
        check(c["javaslicer_extended"] == int(s["extended_differences"] or 0), t)
        check(c["slicer4j_repaired"] == int(d["repaired_differences"] or 0), t)
    totals = Counter()
    for c in counts.values():
        totals.update(c)
    return dict(
        projection=Counter(r["projection"] for r in dynamic.values()),
        primary_pairs=totals["primary"],
        primary_differences=totals["training"] + totals["holdout"],
        shared_pairs=totals["tested"],
        shared_differences={
            k: totals[k] for k in ("fsf", "javaslicer", "javaslicer_extended", "slicer4j_repaired")
        },
    )


def independent(tasks):
    folder = "Independent-JVM-Verification/"
    scenarios = index(folder + "scenario_results.csv", "replay_id")
    counts, differences = Counter(), Counter()
    with ZipFile(ROOT / folder / "jvm_replay.zip") as archive:
        for x in map(json.loads, archive.open("observations.jsonl")):
            counts[x["task_id"]] += 1
            differences[x["task_id"]] += x["original"] != x["fsf"]
        for spec in map(json.loads, archive.open("spec-results.jsonl")):
            key = spec["program_id"] + "-" + spec["scenario_id"]
            for side in ("original", "fsf"):
                for field in ("soundness", "completeness"):
                    check(spec[side][field] == scenarios[key][side + "_" + field], key)
    check(counts.keys() == scenarios.keys(), "JVM observations")
    check(len(scenarios) == CONFIG["independent_jvm"]["tasks"], "JVM coverage")
    for key, row in scenarios.items():
        check(tasks[row["task_id"]]["run_task"] == row["run_task"], key)
        check(counts[key] == int(row["observed_input_pairs"]), key)
        check(differences[key] == int(row["different_input_count"]), key)
    return dict(tasks=len(scenarios), pairs=sum(counts.values()), differences=sum(differences.values()))


def summarize(tasks, static, dynamic, verdicts, pairs):
    definite = [verdicts[t] for t in tasks if verdicts[t]["definite"]]
    preserved = sum(
        all(v["original_" + k] == v["slice_" + k] for k in ("soundness", "completeness"))
        for v in definite
    )
    return {
        "programs": len({r["program_id"] for r in tasks.values()}),
        "tasks": len(tasks),
        "RQ1": {
            name: retention(tasks, {t: rows[t] for t in tasks}, prefix)
            for name, rows, prefix in (
                ("FSF-Slicer", tasks, "fsf_slice_"),
                ("JavaSlicer", static, "default_slice_"),
                ("Slicer4J", dynamic, "slice_"),
                ("JavaSlicer_extended", static, "extended_slice_"),
                ("Slicer4J_repaired", dynamic, "repaired_slice_"),
            )
        },
        "RQ2": timings(tasks, pairs),
        "RQ3": dict(
            definite=len(definite),
            preserved=preserved,
            conclusive_preservation_pct=100 * preserved / len(tasks),
            inconclusive=Counter(verdicts[t]["reason"] for t in tasks if not verdicts[t]["definite"]),
            **{
                k + "_agreements": sum(v["original_" + k] == v["slice_" + k] for v in definite)
                for k in ("soundness", "completeness")
            },
        ),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--by-category", action="store_true")
    args = parser.parse_args()
    tasks = index("task_manifest.csv")
    programs = index("program_manifest.csv", "program_id")
    verdicts = index("verdicts.jsonl")
    static = index("FSF-Slicer-JavaSlicer/tasks.csv")
    dynamic = index("FSF-Slicer-Baseline/current_inputs.csv")
    check(len(tasks) == CONFIG["tasks"] and len(programs) == CONFIG["programs"], "Inventory")
    sizes = Counter(row["program_id"] for row in tasks.values())
    check(sizes == {p: int(x["scenario_count"]) for p, x in programs.items()}, "Programs")
    for rows in (verdicts, static, dynamic):
        check(tasks.keys() == rows.keys(), "Task coverage")
        for t, row in rows.items():
            check(row["run_task"] == tasks[t]["run_task"], t)
    pairs = trials_by_task(tasks, verdicts)
    result = summarize(tasks, static, dynamic, verdicts, pairs)
    result["baseline_replay"] = replay(tasks, static, dynamic)
    result["independent_jvm"] = independent(tasks)
    if args.by_category:
        groups = defaultdict(dict)
        for t, row in tasks.items():
            groups[row["category"]][t] = row
        result["categories"] = {
            name: summarize(group, static, dynamic, verdicts, pairs) for name, group in groups.items()
        }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()

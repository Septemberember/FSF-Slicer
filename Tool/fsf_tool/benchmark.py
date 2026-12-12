from __future__ import annotations
import csv
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import random
import statistics
import time

import yaml
from .errors import FSFToolError
from .models import FunctionalScenario, SLICING_MODES, _UniqueLoader, _fields
from .pipeline import analyze, load_spec, runtime_metadata


SIZE_METRICS = ("loc_ratio", "executable_statements_ratio", "cyclomatic_complexity_ratio")
PHASES = ("dynamic_execution", "path_derivation", "smt_solving")
TIMING_PAIRS = {
    "verification": ("original_verify_ms", "slice_verify_ms"),
    "construction_and_verification": ("original_verify_ms", "amortized_slice_total_ms"),
    "independent_construction_and_verification": ("original_verify_ms", "slice_total_ms"),
    **{stage: (f"original_{stage}_ms", f"slice_{stage}_ms") for stage in PHASES},
}
VERDICT_KEYS = ("original_soundness", "original_completeness", "slice_soundness", "slice_completeness")


def cluster_interval(rows, value_key, seed=0, draws=2000):
    groups = {}
    for row in rows:
        value = row.get(value_key)
        if value is not None:
            groups.setdefault(row["program_id"], []).append(float(value))
    if not groups:
        return {"mean": None, "ci95": None, "programs": 0}
    values = list(groups.values())
    mean = statistics.mean(x for group in values for x in group)
    if len(values) < 2:
        return {"mean": mean, "ci95": None, "programs": len(values)}
    rng = random.Random(seed)
    samples = []
    clusters = [(sum(group), len(group)) for group in values]
    for _ in range(draws):
        sums, counts = zip(*(rng.choice(clusters) for _ in clusters))
        samples.append(sum(sums) / sum(counts))
    samples.sort()
    return {
        "mean": mean,
        "ci95": [samples[int(0.025 * draws)], samples[min(draws - 1, int(0.975 * draws))]],
        "programs": len(values),
    }


def _mean(values):
    return statistics.fmean(values) if values else None


def _numeric(row, key):
    value = row.get(key)
    if value is None or value == "":
        return None
    value = float(value)
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"{key} must be a finite, nonnegative measurement.")
    return value


def _task_measurements(runs):
    size, timing = {}, {}
    if any(row.get("compile_ok") in (False, "False") for row in runs):
        return size, timing
    for key in SIZE_METRICS:
        values = [_numeric(row, key) for row in runs]
        if None not in values:
            size[key] = _mean(values)
    for key, (original, sliced) in TIMING_PAIRS.items():
        a = [_numeric(row, original) for row in runs]
        b = [_numeric(row, sliced) for row in runs]
        if None in a or None in b:
            continue
        if key not in PHASES and (0 in a or 0 in b):
            continue
        timing[key] = (
            _mean(a),
            _mean(b),
            statistics.variance(a) if len(a) > 1 else None,
            statistics.variance(b) if len(b) > 1 else None,
        )
    return size, timing


def _judgment_kind(runs):
    outcomes = {tuple(row.get(key) for key in VERDICT_KEYS) for row in runs}
    if any(any(value in (None, "") for value in pair) for pair in outcomes):
        return "unavailable", None
    if len(outcomes) != 1:
        return "unstable_across_repeats", None
    original_s, original_c, slice_s, slice_c = outcomes.pop()
    soundness = {"sound", "unsound"}
    completeness = {"complete", "incomplete"}
    original = original_s in soundness and original_c in completeness
    sliced = slice_s in soundness and slice_c in completeness
    if original and sliced:
        return "both_definite", (original_s == slice_s, original_c == slice_c)
    if original or sliced:
        return ("only_original_definite" if original else "only_slice_definite"), None
    return "both_inconclusive", None


def _summarize_tasks(tasks):
    counts = Counter()
    size_values = defaultdict(list)
    timing_values = defaultdict(list)
    sound = complete = agreement = 0
    for task in tasks:
        classification, matching = task["judgments"]
        counts[classification] += 1
        if matching:
            sound += matching[0]
            complete += matching[1]
            agreement += all(matching)
        for key, value in task["size"].items():
            size_values[key].append(value)
        for key, value in task["timing"].items():
            timing_values[key].append(value)
    timing = {}
    for key in TIMING_PAIRS:
        values = timing_values[key]
        ratios = [b / a for a, b, _, _ in values if a > 0]

        def pooled_sd(position):
            variances = [value[position] for value in values if value[position] is not None]
            return math.sqrt(statistics.fmean(variances)) if variances else None

        timing[key] = {
            "paired_tasks": len(values),
            "ratio_tasks": len(ratios),
            "ratio": _mean(ratios),
            "original_ms": _mean([a for a, _, _, _ in values]),
            "slice_ms": _mean([b for _, b, _, _ in values]),
            "saving_ms": _mean([a - b for a, b, _, _ in values]),
            "original_pooled_sd_ms": pooled_sd(2),
            "slice_pooled_sd_ms": pooled_sd(3),
        }
    definite = counts["both_definite"]
    judgments = {
        kind: counts[kind]
        for kind in (
            "both_definite",
            "both_inconclusive",
            "only_original_definite",
            "only_slice_definite",
            "unavailable",
            "unstable_across_repeats",
            "missing_repetitions",
        )
    }
    judgments.update(
        {
            "soundness_matches": sound,
            "completeness_matches": complete,
            "both_match": agreement,
            "soundness_agreement": sound / definite if definite else None,
            "completeness_agreement": complete / definite if definite else None,
            "conclusive_preservation": agreement / len(tasks) if tasks else None,
        }
    )
    return {
        "tasks": len(tasks),
        "programs": len({t["program_id"] for t in tasks}),
        "complete_repetitions": len(tasks) - counts["missing_repetitions"],
        "size": {
            key: {"tasks": len(size_values[key]), "ratio": _mean(size_values[key])}
            for key in SIZE_METRICS
        },
        "timing": timing,
        "judgments": judgments,
    }


def summarize_paired_rows(rows, expected_repeats=None):
    grouped = defaultdict(dict)
    categories = {}
    mode = None
    for row in rows:
        this_mode = row.get("mode", "fsf")
        if mode is not None and mode != this_mode:
            raise ValueError("Summarize each slicing mode separately.")
        mode = this_mode
        key = (row["program_id"], row["task_id"], row["scenario_id"])
        repeat = int(row["repeat"])
        if repeat < 1 or repeat in grouped[key]:
            raise ValueError(f"Invalid or duplicate repeat {repeat} for {key}.")
        grouped[key][repeat] = row
        category = row.get("category") or "Unspecified"
        if categories.setdefault(key, category) != category:
            raise ValueError(f"Inconsistent category for {key}.")
    by_category = defaultdict(list)
    tasks = []
    required = set(range(1, expected_repeats + 1)) if expected_repeats is not None else None
    for key, repeats in grouped.items():
        runs = list(repeats.values())
        if required is not None and repeats.keys() != required:
            size, timing, judgments = {}, {}, ("missing_repetitions", None)
        else:
            size, timing = _task_measurements(runs)
            judgments = _judgment_kind(runs)
        task = {"program_id": key[0], "size": size, "timing": timing, "judgments": judgments}
        tasks.append(task)
        by_category[categories[key]].append(task)
    return {
        "overall": _summarize_tasks(tasks),
        "categories": {key: _summarize_tasks(group) for key, group in sorted(by_category.items())},
    }


def run_benchmark(manifest_path, output_dir, repeats=10, seed=0, modes=("fsf",)):
    if repeats < 1 or repeats > 1000:
        raise FSFToolError("repeats must be in [1,1000].")
    if not modes or len(set(modes)) != len(modes) or any(mode not in SLICING_MODES for mode in modes):
        raise FSFToolError(f"modes must be distinct values: {', '.join(SLICING_MODES)}.")
    source = Path(manifest_path).resolve()
    raw = yaml.load(source.read_text(encoding="utf-8"), Loader=_UniqueLoader)
    _fields(raw, {"tasks", "description"}, "benchmark manifest")
    tasks = raw.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        raise FSFToolError("Manifest tasks must be a nonempty list.")
    ids = set()
    for task in tasks:
        _fields(task, {"id", "program_id", "category", "java", "fsf"}, "benchmark task")
        if any(not isinstance(task.get(k), str) or not task[k] for k in ("id", "java", "fsf")):
            raise FSFToolError("Each benchmark task needs string id, java and fsf fields.")
        if any(
            not isinstance(task[k], str) or not task[k].strip()
            for k in ("program_id", "category")
            if k in task
        ):
            raise FSFToolError("Benchmark categories and program IDs must be nonempty strings.")
        FunctionalScenario(task["id"], "true", "true")
        if task["id"].casefold() in ids:
            raise FSFToolError("Duplicate benchmark task ID.")
        ids.add(task["id"].casefold())
    root = Path(output_dir)
    root.mkdir(parents=True, exist_ok=True)
    rows, failures, unavailable = [], [], []
    jobs = [(repeat, mode, task) for repeat in range(repeats) for mode in modes for task in tasks]
    random.Random(seed).shuffle(jobs)
    for repeat, mode, task in jobs:
        folder = root / task["id"] / mode / f"run-{repeat + 1:03d}"
        folder.mkdir(parents=True, exist_ok=True)
        spec = None
        task_fields = {
            "program_id": task.get("program_id", task["id"]),
            "task_id": task["id"],
            "category": task.get("category", "Unspecified"),
            "mode": mode,
            "repeat": repeat + 1,
        }
        try:
            spec = load_spec(source.parent / task["java"], source.parent / task["fsf"])
            spec.config.slicing_mode = mode
            spec.config.compare_original = True
            effective = folder / "effective.fsf.yaml"
            effective.write_text(yaml.safe_dump(spec.to_dict(), sort_keys=False), encoding="utf-8")
            pipeline_start = time.perf_counter()
            result = analyze(source.parent / task["java"], effective, folder)
            pipeline_ms = (time.perf_counter() - pipeline_start) * 1000
            job_rows = []
            for scenario_id, sliced in result["sliced_results"].items():
                original = result["original_results"][scenario_id]
                info = result["slices"][scenario_id]
                om, sm = info["original_metrics"], info["slice_metrics"]
                row = {
                    **task_fields,
                    "scenario_id": scenario_id,
                    "seed": spec.config.random_seed,
                    "original_verify_ms": original["elapsed_ms"],
                    "slice_verify_ms": sliced["elapsed_ms"],
                    "slicing_ms": info["elapsed_ms"],
                    "graph_ms": result["graph_construction_ms"],
                    "pipeline_ms": pipeline_ms,
                    "compile_ok": info["compile_ok"],
                    "original_soundness": original["soundness"]["status"],
                    "slice_soundness": sliced["soundness"]["status"],
                    "original_completeness": original["completeness"]["status"],
                    "slice_completeness": sliced["completeness"]["status"],
                    "agreement": result["comparison"][scenario_id]["judgment_agreement"],
                    "behavior": result["comparison"][scenario_id]
                    .get("behavior", {})
                    .get("status", "not_checked"),
                    "original_paths": len(original["paths"]),
                    "slice_paths": len(sliced["paths"]),
                }
                row["paired_verify_delta_ms"] = row["slice_verify_ms"] - row["original_verify_ms"]
                row["slice_total_ms"] = row["slice_verify_ms"] + row["slicing_ms"] + row["graph_ms"]
                row["amortized_slice_total_ms"] = (
                    row["slice_verify_ms"] + row["slicing_ms"] + row["graph_ms"] / len(result["slices"])
                )
                for side, report in [("original", original), ("slice", sliced)]:
                    for phase in PHASES:
                        row[f"{side}_{phase}_ms"] = report.get("phase_ms", {}).get(phase)
                for key in SIZE_METRICS:
                    metric = key.removesuffix("_ratio")
                    row[key] = sm[metric] / om[metric] if om[metric] else None
                job_rows.append(row)
            rows.extend(job_rows)
        except Exception as exc:
            failures.append(
                {
                    "task_id": task["id"],
                    "mode": mode,
                    "repeat": repeat + 1,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
            if spec is not None:
                unavailable.extend({**task_fields, "scenario_id": item.id} for item in spec.scenarios)
    rows.sort(key=lambda r: (r["mode"], r["program_id"], r["scenario_id"], r["repeat"]))
    if rows:
        with (root / "runs.csv").open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    summary = {
        "environment": runtime_metadata(),
        "repeats": repeats,
        "seed": seed,
        "rows": len(rows),
        "failures": failures,
        "aggregation": (
            "The seed shuffles jobs. Solver seeds come from each FSF. paper_metrics averages each "
            "route over the requested repetitions before dividing slice by original, then weights tasks "
            "equally. Unavailable named scenarios are retained. Families whose specification could not "
            "be read appear in failures. SD is pooled within tasks. The construction_and_verification "
            "endpoint includes slicing and a per-scenario share of slicer initialization. Compilation "
            "and report generation are outside this endpoint. Timing deltas are slice minus original, "
            "and saving_ms is original minus slice. All timings are milliseconds."
        ),
        "modes": {},
    }
    for mode in modes:
        group = [r for r in rows if r["mode"] == mode]
        summary["modes"][mode] = {
            key: cluster_interval(group, key)
            for key in (
                "paired_verify_delta_ms",
                "original_verify_ms",
                "slice_verify_ms",
                "amortized_slice_total_ms",
                *SIZE_METRICS,
            )
        }
        summary["modes"][mode]["paper_metrics"] = summarize_paired_rows(
            group + [r for r in unavailable if r["mode"] == mode], repeats
        )
        summary["modes"][mode]["conclusive_agreement_rows"] = sum(
            r["agreement"] == "agree" for r in group
        )
        summary["modes"][mode]["inconclusive_rows"] = sum(
            r["agreement"] == "inconclusive" for r in group
        )
        summary["modes"][mode]["behavior_equivalent_rows"] = sum(
            r["behavior"] == "equivalent" for r in group
        )
    (root / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary

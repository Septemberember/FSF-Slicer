import argparse
import csv
import gzip
import hashlib
import io
import json
import math
import random
from collections import Counter, defaultdict
from pathlib import Path
from statistics import fmean, variance
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parent
REPEATS = 10
PHASES = {
    "dynamic": ["verifier_execution", "replay_concrete", "jvm_execution_trace"],
    "path_derivation": ["verifier_path", "replay_path_and_checks"],
    "smt": ["verifier_solver", "additional_solver"],
    "construction": ["pdg", "other_construction"],
    "overhead": [
        "query_transport",
        "jvm_instrumentation",
        "jvm_other_inside",
        "jvm_outside",
        "evidence_json",
        "route_overhead",
        "remaining",
    ],
}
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


def trials_by_task(tasks, verdicts, timings=None, clocks=None):
    pairs = defaultdict(dict)
    routes = {}
    if timings is None:
        timings = records("timing_raw.jsonl")
    if clocks is None:
        clocks = records("clock_routes.csv.gz")
    for row in timings:
        t, i = row["task_id"], row["repeat"]
        check(row["run_task"] == tasks[t]["run_task"] and i not in pairs[t], (t, i))
        check(
            math.isclose(
                row["slice_total_ms"],
                row["construction_ms"] + row["slice_verify_ms"] + row["slice_route_overhead_ms"],
            ),
            (t, i),
        )
        check(row["rq3_definite_pair"] == verdicts[t]["definite"], (t, i))
        pairs[t][i] = row
        for side in ("original", "slice"):
            routes[row["run_task"], i, side] = row
    for clock in clocks:
        side = clock["side"]
        key = clock["task"], int(clock["iteration"]), side
        row = routes.pop(key)
        a, b = int(clock["start_ns"]), int(clock["end_ns"])
        check(a <= b and (b - a) / 1e6 == row[side + "_total_ms"], key)
        check(float(clock["start_ms"]) == a / 1e6 and float(clock["end_ms"]) == b / 1e6, key)
        check(float(clock["route_overhead"]) == row[side + "_route_overhead_ms"], key)
        parts = {k: math.fsum(float(clock[f]) for f in fields) for k, fields in PHASES.items()}
        for phase in ("dynamic", "path_derivation", "smt"):
            check(math.isclose(parts[phase], row[f"{side}_{phase}_ms"], abs_tol=1e-8), (key, phase))
        check(math.isclose(sum(parts.values()), row[side + "_total_ms"], abs_tol=1e-8), key)
        construction = row["construction_ms"] if side == "slice" else 0
        check(math.isclose(parts["construction"], construction, abs_tol=1e-8), key)
    check(not routes and tasks.keys() == pairs.keys(), "Timing coverage")
    expected = set(range(1, REPEATS + 1))
    for task, trials in pairs.items():
        check(trials.keys() == expected, task)
    return pairs


def timings(tasks, pairs):
    result = {}
    for phase in ("dynamic", "path_derivation", "smt", "total"):
        means = {
            t: [
                fmean(x[f"{s}_{phase}_ms"] for x in pairs[t].values())
                for s in ("original", "slice")
            ]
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
    result["saving_ms"] = result["total"]["original_ms"] - result["total"]["slice_ms"]
    result["mean_task_reduction_pct"] = 100 * (1 - result["total"]["ratio"])
    result["construction_ms"] = fmean(
        x["construction_ms"] for t in tasks for x in pairs[t].values()
    )
    result["faster_tasks"] = sum(b < a for a, b in means.values())
    groups = defaultdict(list)
    for t, (a, b) in means.items():
        groups[tasks[t]["program_id"]].append((a - b, b / a))
    units = [(len(g), sum(a for a, b in g), sum(b for a, b in g)) for g in groups.values()]
    rng = random.Random(0)
    savings, ratios = [], []
    for _ in range(2000):
        n, delta, ratio = map(sum, zip(*(rng.choice(units) for _ in units)))
        savings.append(delta / n)
        ratios.append(ratio / n)
    for name, series in (("saving_ms_ci95", savings), ("total_ratio_ci95", ratios)):
        series.sort()
        result[name] = [series[i] for i in (50, 1950)]
    return result


def hash_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha(path):
    return hash_bytes(path.read_bytes())


def sources(tasks, programs, static, dynamic):
    for m in programs.values():
        check(
            sha(ROOT.parent / m["java_file"])
            == m["release_java_sha256"]
            == m["measured_java_sha256"],
            m["java_file"],
        )
        check(sha(ROOT.parent / m["fsf_file"]) == m["spec_sha256"], m["fsf_file"])
    for rel, name, rows, column in [
        ("FSF-Slicer-JavaSlicer", "JavaSlicer", static, "default_slice_sha256"),
        ("FSF-Slicer-JavaSlicer", "JavaSlicer-extended", static, "extended_slice_sha256"),
        ("FSF-Slicer-Baseline", "Slicer4J", dynamic, "slice_sha256"),
    ]:
        with ZipFile(ROOT / rel / (name + ".zip")) as z:
            files = {p.split("/", 1)[0]: p for p in z.namelist()}
            check(len(z.namelist()) == len(files) == len(rows), name)
            for t, m in tasks.items():
                key = m["baseline_task"]
                check(
                    rows[t]["baseline_task"] == key
                    and hash_bytes(z.read(files[key])) == rows[t][column],
                    (name, t),
                )
    files = (
        "FSF-Slicer-Baseline/validation/retrace.py",
        "FSF-Slicer-Baseline/runtime/models.zip",
        "FSF-Slicer-Baseline/runtime/DynamicSlicingLogger.jar",
        "FSF-Slicer-Baseline/native.jsonl",
        "FSF-Slicer-Baseline/slicer4j-inputs/frozen-inputs.jsonl",
        "FSF-Slicer-JavaSlicer/upstream/releases/1.3.1/sdg-cli.jar",
    )
    hashes = ROOT.parent / "SHA256SUMS"
    if hashes.exists():
        expected = {
            p: h for h, p in (line.split("  ", 1) for line in hashes.read_text().splitlines())
        }
        for path in files:
            check(sha(ROOT / path) == expected["Experimental-results/" + path], path)


def replay(tasks, static, dynamic):
    prefix = "FSF-Slicer-Baseline/"
    path = prefix + "slicer4j-inputs/frozen-inputs.jsonl"
    frozen = index(path)
    native = index(prefix + "native.jsonl", "baseline_task")
    check(
        native.keys() == frozen.keys() == {t["baseline_task"] for t in tasks.values()},
        "Training coverage",
    )
    with ZipFile(ROOT / prefix / "native_evidence.zip") as z:
        files = set()
        for key, n in native.items():
            f = frozen[key]
            check(
                hash_bytes(json.dumps(f["training_values"]).encode()) == n["training_sha256"], key
            )
            logs = {}
            for name, digest in n["sha256"].items():
                member = key + "/" + name
                files.add(member)
                logs[name] = z.read(member)
                check(hash_bytes(logs[name]) == digest, member)
            lines = sorted(
                {
                    int(s.rsplit(":", 1)[-1])
                    for s in logs["slice.log"].decode().splitlines()
                    if s.startswith(n["class_name"] + ":")
                }
            )
            calls = sum(
                b":LINENO:7:FILE:Driver:" in s and b"void println(java.lang.Object)" in s
                for s in logs["trace.log_icdg.log"].splitlines()
            )
            check(
                calls == n["training"] == len(f["training_values"]) and lines == n["native_lines"],
                key,
            )
        check(files == set(z.namelist()) and len(files) == len(z.namelist()), "Trace log coverage")
    counts = defaultdict(Counter)
    details = defaultdict(dict)
    labels = ("original", "fsf", "javaslicer", "javaslicer_extended", "slicer4j")
    seen = defaultdict(set)
    encountered = {}
    for row in records(prefix + "observations.csv.gz"):
        tag = row["run_task"]
        c = counts[tag]
        check(row["T"] == "true", tag)
        args = json.loads(row["arguments"])
        point = (tag, row["arguments"])
        outputs = tuple((row[x], row["D_" + x]) for x in labels)
        if point in encountered:
            check(row["source"] == "first_grid" and encountered[point] == outputs, point)
        else:
            encountered[point] = outputs
        seen[tag].add(row["arguments"])
        source = row["source"].split("+")[0]
        part = source.split(".")[0]
        group = part if part in ("training", "holdout") else "extra"
        if group != "extra":
            check(source not in details[tag], tag)
            details[tag][source] = args
        c["input_rows"] += 1
        if not row["original"]:
            check(not any(row[k] or row["D_" + k] for k in labels), tag)
            c["prefix_inputs"] += 1
            continue
        c["tested"] += 1
        c[group + "_tested"] += 1
        for k in labels:
            check(row[k] != "" and row["D_" + k] != "", (tag, k))
            diff = row["original"] != row[k]
            c[k + "_differences"] += diff
            c[k + "_" + group + "_differences"] += diff
            c[k + "_D_failures"] += row["D_" + k] != "true"
    check(counts.keys() == {r["run_task"] for r in tasks.values()}, "Observation tasks")
    for t, m in tasks.items():
        key = m["baseline_task"]
        tag = m["run_task"]
        n, f, s, d, c = native[key], frozen[key], static[t], dynamic[t], counts[tag]
        check(
            d["native_lines"] == ",".join(map(str, n["native_lines"]))
            and d["trace_kind"] == n["trace_kind"],
            tag,
        )
        check(
            c["tested"] > 0 and n["trace_kind"] == "standard" and d["replay_status"] == "replayed",
            tag,
        )
        check(int(d["original_D_failures"] or 0) == c["original_D_failures"], tag)
        for group in ("training", "holdout"):
            vectors = f[group + "_values"]
            check(len(vectors) == int(d[group]) == n[group], tag)
            for j, vector in enumerate(vectors):
                point = {x["name"]: v for x, v in zip(f["parameters"], vector, strict=True)}
                check(details[tag][group + "." + str(j)] == point, (tag, group, j))
        check(len(details[tag]) == n["training"] + n["holdout"], tag)
        for tool, row, start in (
            ("fsf", d, "fsf_"),
            ("javaslicer", s, "default_"),
            ("javaslicer_extended", s, "extended_"),
            ("slicer4j", d, ""),
        ):
            check(int(row[start + "D_failures"] or 0) == c[tool + "_D_failures"], tag)
            for part in ("", "training_", "holdout_", "extra_"):
                amount = c[part + "tested"]
                diff = row[start + part + "differences"]
                check(
                    amount == int(row[start + part + "tested"]) and (diff == "") == (amount == 0),
                    tag,
                )
                check(int(diff or 0) == c[tool + "_" + part + "differences"], (tag, tool))
    totals = Counter()
    for c in counts.values():
        totals.update(c)
    fresh = Counter()
    other = set()
    for row in records(prefix + "validation/fresh_observations.csv.gz"):
        tag = row["run_task"]
        check(tag in seen and row["arguments"] not in seen[tag] and row["T"] == "true", tag)
        seen[tag].add(row["arguments"])
        other.add(tag)
        fresh["observations"] += 1
        for tool in labels:
            check(row[tool] != "" and row["D_" + tool] != "", tag)
            fresh[tool + "_differences"] += row[tool] != row["original"]
            fresh[tool + "_D_failures"] += row["D_" + tool] != "true"
    fresh["observed_tasks"] = len(other)
    ref = json.loads((ROOT / prefix / "validation/fresh_summary.json").read_bytes())
    check(all(value == ref[k] for k, value in fresh.items()), "Additional inputs")
    check(not totals["prefix_inputs"], "Incomplete observations")
    return dict(
        projection=Counter(r["projection"] for r in dynamic.values()),
        trace_kind=Counter(r["trace_kind"] for r in dynamic.values()),
        replay_status=Counter(r["replay_status"] for r in dynamic.values()),
        shared_pairs=totals["tested"],
        distinct_shared_pairs=len(encountered),
        repeated_grid_checks=totals["tested"] - len(encountered),
        distinct_pairs_including_fresh=len(encountered) + fresh["observations"],
        prefix_inputs=totals["prefix_inputs"],
        differences={k: totals[k + "_differences"] for k in labels},
        splits={
            g: dict(
                tested=totals[g + "_tested"],
                **{k: totals[k + "_" + g + "_differences"] for k in labels},
            )
            for g in ("training", "holdout", "extra")
        },
        fresh_inputs=fresh,
    )


def independent(tasks, verdicts):
    folder = "Independent-JVM-Verification/"
    scenarios = index(folder + "scenario_results.csv", "replay_id")
    output = {}
    with ZipFile(ROOT / folder / "jvm_replay.zip") as z:
        check(
            {"replay.py", "evaluate_spec.py", "run_jvm.py", "cases.jsonl"}.issubset(z.namelist()),
            "JVM replay files",
        )
        for c in map(json.loads, z.open("cases.jsonl")):
            key = c["task_id"]
            task = tasks[scenarios[key]["task_id"]]
            check(
                c["experiment_task"] == task["task_id"] and c["scenario_id"] == task["scenario_id"],
                key,
            )
            check(hash_bytes(z.read(c["slice_path"])) == c["slice_sha256"], key)
            check(
                hash_bytes(z.read(c["release_slice_path"]))
                == c["release_slice_sha256"]
                == task["release_slice_sha256"],
                key,
            )
            check(sha(ROOT.parent / c["dataset_spec_path"]) == c["authored_spec_sha256"], key)
        archived = {v["task_id"]: v for v in map(json.loads, z.open("archived-tbfv.jsonl"))}
        check(archived.keys() == scenarios.keys(), "JVM labels")
        for mode, start in (("archived", "archived/"), ("release", "")):
            observed, differences = Counter(), Counter()
            keys = set()
            for x in map(json.loads, z.open(start + "observations.jsonl")):
                key = x["task_id"]
                ident = (key, x["input"])
                check(ident not in keys and -100 <= x["input"] <= 100, ident)
                keys.add(ident)
                observed[key] += 1
                differences[key] += x["original"] != x["fsf"]
            check(observed.keys() == scenarios.keys(), mode)
            labels = Counter()
            for spec in map(json.loads, z.open(start + "spec-results.jsonl")):
                key = spec["program_id"] + "-" + spec["scenario_id"]
                s = scenarios[key]
                check(s["run_task"] == tasks[s["task_id"]]["run_task"], key)
                check(
                    observed[key] == spec["observed_input_pairs"] == int(s["observed_input_pairs"]),
                    key,
                )
                check(
                    differences[key]
                    == spec["different_input_count"]
                    == int(s["different_input_count"]),
                    key,
                )
                actual = []
                for side in ("original", "fsf"):
                    check(
                        all(
                            spec[side][k] == s[side + "_" + k]
                            for k in ("soundness", "completeness")
                        ),
                        key,
                    )
                    actual.append(spec[side]["soundness"] + "/" + spec[side]["completeness"])
                if mode == "archived":
                    history = archived[key]["archived_tbfv"]
                    status = "no_verdict"
                    if history:
                        (record,) = history
                        old = [
                            record[k]["soundness"] + "/" + record[k]["completeness"]
                            for k in ("original", "slice")
                        ]
                        status = (
                            "partial_or_inconclusive"
                            if record["archive_status"] != "definite"
                            else "match"
                            if actual == old
                            else "mismatch"
                        )
                    check(status == s["compare_archived_tbfv"], key)
                else:
                    v = verdicts[s["task_id"]]
                    current = [
                        v[k + "_soundness"] + "/" + v[k + "_completeness"]
                        for k in ("original", "slice")
                    ]
                    status = (
                        "inconclusive"
                        if not v["definite"]
                        else "match"
                        if actual == current
                        else "mismatch"
                    )
                    check(status == s["compare_fresh_tbfv"], key)
                labels[status] += 1
            check(sum(labels.values()) == len(scenarios) == 159, mode)
            output[mode] = dict(
                programs=len({s["program_id"] for s in scenarios.values()}),
                tasks=len(observed),
                pairs=sum(observed.values()),
                differences=sum(differences.values()),
                verdicts=labels,
            )
    return output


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
            )
        },
        "Slicer4J_standard": retention(
            tasks,
            {t: dynamic[t] for t in tasks if dynamic[t]["trace_kind"] == "standard"},
            "slice_",
        ),
        "RQ2": timings(tasks, pairs),
        "RQ3": dict(
            definite=len(definite),
            preserved=preserved,
            conclusive_preservation_pct=100 * preserved / len(tasks),
            inconclusive=Counter(
                verdicts[t]["reason"] for t in tasks if not verdicts[t]["definite"]
            ),
            **{
                k + "_agreements": sum(v["original_" + k] == v["slice_" + k] for v in definite)
                for k in ("soundness", "completeness")
            },
        ),
    }


def domain_follow_up(tasks, verdicts):
    prefix = "Domain-verification/"
    cases = index(prefix + "checks.csv", "run_task")
    minima = index(prefix + "witnesses.jsonl", "run_task")
    expected = {
        x["run_task"]: x
        for x in tasks.values()
        if verdicts[x["task_id"]]["reason"] == "EMPTY_T_WITHIN_BOUNDS"
    }
    check(cases.keys() == expected.keys() == minima.keys(), "Unmapped boundary cases")
    checks = Counter()
    pairs = Counter()
    witnesses = defaultdict(set)
    for row in records(prefix + "observations.csv"):
        key = row["run_task"]
        check(key in cases and row["T"] == "true" and row["input"] not in witnesses[key], key)
        witnesses[key].add(row["input"])
        checks[key] += 1
        if cases[key]["outcome_kind"] == "divergence":
            check(not any(row[k] for k in ("original", "slice", "D_original", "D_slice")), key)
        else:
            check(
                row["original"] == row["slice"] != ""
                and row["D_original"] == row["D_slice"] == "true",
                key,
            )
            check(
                row["original"].startswith("throw:") == (cases[key]["outcome_kind"] == "exception"),
                key,
            )
            pairs[key] += 1
    for key, r in cases.items():
        check(
            r["witness"] in witnesses[key] and json.loads(r["witness"]) == minima[key]["input"], key
        )
        check(
            max(map(abs, minima[key]["input"].values()))
            == int(r["minimum_radius"])
            > int(r["radius"]),
            key,
        )
        check(
            r["original_method"] == r["slice_method"]
            and r["slice_sha256"] == expected[key]["release_slice_sha256"],
            key,
        )
        check(
            r["status"]
            == {
                "return": "functional_relation_verified",
                "exception": "exception_event_verified",
                "divergence": "divergence_verified",
            }[r["outcome_kind"]],
            key,
        )
        check(checks[key] == int(r["jvm_T_checks"]) and pairs[key] == int(r["outcome_pairs"]), key)
    queries = index(prefix + "queries.csv", "file")
    with ZipFile(ROOT / prefix / "queries.zip") as z:
        check(set(z.namelist()) == queries.keys() and len(z.namelist()) == len(queries), "Queries")
        for name, q in queries.items():
            check(name.split("/")[1] in cases and hash_bytes(z.read(name)) == q["sha256"], name)
        for key, r in cases.items():
            for k in ("admitted", "below_minimum", "original_bounded", "slice_bounded"):
                check(
                    queries["queries/" + key + "/" + k + ".smt2"]["status"]
                    == ("sat" if k == "admitted" else "unsat"),
                    key,
                )
    with ZipFile(ROOT / prefix / "partition.zip") as z:
        report = json.loads(z.read("summary.json"))
        check(
            report["programs"] == 250
            and report["scenarios"] == len(tasks)
            and report["empty_set_matches_main"]
            and set(report["empty"]) == cases.keys(),
            "Input partitions",
        )
    return dict(
        tasks=len(cases),
        expanded_status=Counter(r["status"] for r in cases.values()),
        methods=Counter(r["original_method"] for r in cases.values()),
        jvm_T_checks=sum(checks.values()),
        outcome_pairs=sum(pairs.values()),
        queries=Counter(q["status"] for q in queries.values()),
        partition=report["partition"],
    )


def input_audit(tasks, programs, verdicts):
    prefix = "Domain-verification/"
    examples = index(prefix + "inputs.csv", "run_task")
    all_results = index(prefix + "results.jsonl", "task")
    extended = index(prefix + "checks.csv", "run_task")
    expected = {r["run_task"] for r in tasks.values()}
    check(examples.keys() == expected == all_results.keys(), "Input table")
    pending = {}
    scoped = Counter()
    for tid, t in tasks.items():
        tag = t["run_task"]
        ex, res, v = examples[tag], all_results[tag], verdicts[tid]
        prog = programs[t["program_id"]]
        check(ex["program"] == res["program"] == prog["java_file"].split("/", 1)[1], tag)
        check(ex["scenario"] == res["scenario"] == t["scenario_id"], tag)
        check(
            ex["T"] == "true"
            and res["input_satisfies_T"]
            and json.loads(ex["input"]) == res["input"],
            tag,
        )
        check(
            res["backend"] == t["backend"] and res["bounded_definite"] == bool(v["definite"]), tag
        )
        agreement = (
            bool(v["soundness_agree"] and v["completeness_agree"]) if v["definite"] else None
        )
        check(agreement == res["bounded_agreement"], tag)
        for side in ("original", "slice"):
            for k in ("soundness", "completeness"):
                check(res[side + "_" + k] == v[side + "_" + k], tag)
        scope = "configured"
        if tag in extended:
            d = extended[tag]
            scope = "Java int"
            check(res["evidence"] == d["status"] and res["method"] == d["original_method"], tag)
            check(
                ex["input"] == d["witness"] and res["minimum_radius"] == int(d["minimum_radius"]),
                tag,
            )
        else:
            check(res["method"] == v["backend"] and res["minimum_radius"] is None, tag)
            check(
                res["evidence"]
                == (
                    "definite_agreement"
                    if agreement
                    else "definite_disagreement"
                    if agreement is False
                    else "inconclusive"
                ),
                tag,
            )
        check(ex["scope"] == res["scope"] == scope, tag)
        scoped[scope] += 1
        check(
            res["same_observation"]
            == (ex["same_observation"] == "true")
            == (ex["original"] == ex["slice"]),
            tag,
        )
        pending[tag, ex["input"]] = ex
    for x in records(prefix + "observations.csv"):
        r = x["run_task"], x["input"]
        pending[r] = x
    required = len(pending)
    for row in records("FSF-Slicer-Baseline/observations.csv.gz"):
        key = row["run_task"], row["arguments"]
        if key not in pending:
            continue
        example = pending.pop(key)
        for a, b in (
            ("T", "T"),
            ("original", "original"),
            ("D_original", "D_original"),
            ("slice", "fsf"),
            ("D_slice", "D_fsf"),
        ):
            check(row[b] == example[a], (key, a, row[b], example[a]))
    check(not pending, ("Missing observation", list(pending)[:2]))
    return dict(
        tasks=len(examples),
        scope=scoped,
        confirmed_inputs=required,
        output_differences=sum(x["same_observation"] != "true" for x in examples.values()),
        original_D_failures=sum(x["D_original"] != "true" for x in examples.values()),
    )


def graph_audit(tasks, static):
    native = index("FSF-Slicer-Baseline/native.jsonl", "baseline_task")
    groups = {}
    kept = set()
    for t, item in tasks.items():
        s = static[t]
        name = item["program_id"]
        check(s["default_slice_sha256"] == s["direct_sha256"] == s["union_sha256"], t)
        check(s["normalized_sha256"] == native[item["baseline_task"]]["normalized_sha256"], t)
        keys = (
            "return_sites",
            "graph_vertices",
            "graph_edges",
            "seeds",
            "per_site_nodes",
            "default_slice_sha256",
        )
        signature = [s[k] for k in keys]
        check(signature == groups.setdefault(name, signature), name)
        check(
            int(s["graph_vertices"]) > 0 and int(s["graph_edges"]) > 0 and int(s["seeds"]) > 0, name
        )
        check(
            set(s["return_sites"].split(","))
            == {x.split("=")[0] for x in s["per_site_nodes"].split(",")},
            t,
        )
        if s["normalized_sha256"] == s["default_slice_sha256"]:
            kept.add(t)
    fractions = {}
    for key in METRICS:
        subset = [t for t in tasks if int(tasks[t]["original_" + key])]
        fractions[key] = (
            100
            * math.fsum(
                int(static[t]["default_slice_" + key]) / int(tasks[t]["original_" + key])
                for t in subset
                if t in kept
            )
            / len(subset)
        )
    return dict(
        programs=len(groups),
        return_sites=sum(len(v[0].split(",")) for v in groups.values()),
        identical_normalized_programs=len({tasks[t]["program_id"] for t in kept}),
        identical_normalized_tasks=len(kept),
        identical_contribution_pct=fractions,
        default_tasks_with_differences=sum(
            int(s["default_differences"]) > 0 for s in static.values()
        ),
    )


def timing_control(tasks, verdicts):
    with ZipFile(ROOT / "timing_control.zip") as z:
        with io.TextIOWrapper(z.open("task_manifest.csv"), encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        controls = {r["task_id"]: r for r in rows}
        labels = list(map(json.loads, z.open("verdicts.jsonl")))
        results = {r["task_id"]: r for r in labels}
        check(len(rows) == len(labels) == len(tasks), "Control count")
        check(tasks.keys() == controls.keys() == results.keys(), "Control tasks")
        for t in tasks:
            for field in ("run_task", "program_id", "scenario_id", "category"):
                check(controls[t][field] == tasks[t][field], (t, field))
            for field in (
                "definite",
                "reason",
                "original_soundness",
                "slice_soundness",
                "original_completeness",
                "slice_completeness",
            ):
                check(results[t][field] == verdicts[t][field], (t, field))
        with io.TextIOWrapper(z.open("clock_routes.csv"), encoding="utf-8", newline="") as f:
            trials = map(json.loads, z.open("timing_raw.jsonl"))
            pairs = trials_by_task(controls, results, trials, csv.DictReader(f))
    return timings(controls, pairs)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--by-category", action="store_true")
    args = parser.parse_args()
    tasks = index("task_manifest.csv")
    programs = index("program_manifest.csv", "program_id")
    verdicts = index("verdicts.jsonl")
    static = index("FSF-Slicer-JavaSlicer/tasks.csv")
    dynamic = index("FSF-Slicer-Baseline/current_inputs.csv")
    check(len(tasks) == 740 and len(programs) == 250, "Inventory")
    sizes = Counter(row["program_id"] for row in tasks.values())
    check(sizes == {p: int(x["scenario_count"]) for p, x in programs.items()}, "Programs")
    for rows in (verdicts, static, dynamic):
        check(tasks.keys() == rows.keys(), "Task coverage")
        for t, row in rows.items():
            check(row["run_task"] == tasks[t]["run_task"], t)
    sources(tasks, programs, static, dynamic)
    pairs = trials_by_task(tasks, verdicts)
    for t, v in verdicts.items():
        check(v["backend"] == tasks[t]["backend"], t)
        for k in ("soundness", "completeness"):
            check(
                v[k + "_agree"]
                == (int(v["original_" + k] == v["slice_" + k]) if v["definite"] else None),
                t,
            )
    result = summarize(tasks, static, dynamic, verdicts, pairs)
    result["timing_control"] = timing_control(tasks, verdicts)
    result["baseline_replay"] = replay(tasks, static, dynamic)
    result["independent_jvm"] = independent(tasks, verdicts)
    result["domain_follow_up"] = domain_follow_up(tasks, verdicts)
    result["java_input_audit"] = input_audit(tasks, programs, verdicts)
    result["java_graph_audit"] = graph_audit(tasks, static)
    if args.by_category:
        groups = defaultdict(dict)
        for t, row in tasks.items():
            groups[row["category"]][t] = row
        result["categories"] = {
            name: summarize(group, static, dynamic, verdicts, pairs)
            for name, group in groups.items()
        }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()

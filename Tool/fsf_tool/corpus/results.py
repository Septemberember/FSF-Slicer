import csv
import gzip
import json
import math
import random
from collections import Counter, defaultdict
from statistics import fmean, variance

from .compile import FIELDS, recount
from .inputs import check, code_hashes, dump, lines, read, sha

PHASES = dict(
    dynamic="dynamic_execution_ms",
    path_derivation="path_derivation_ms",
    smt="smt_solving_ms",
    total="verify_ms",
)
SIDES = ("original", "slice")
VERDICTS = ("soundness", "completeness")
COUNTS = (
    "paths",
    "admitted",
    "replayed",
    "seed_witnesses",
    "comparable",
    "jvm_conflicts",
    "prefix_checks",
    "prefix_unknown",
    "prefix_unsupported",
    "invalid_certificate",
)


def csv_file(file, rows, fields=None):
    with file.open("w", newline="", encoding="utf-8") as target:
        writer = csv.DictWriter(target, fieldnames=fields or list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def verify_inventory(root):
    protocol = read(root / "runs/protocol.json")
    check(not read(root / "runs/finish.json")["failures"], "Incomplete experiment")
    check(
        protocol["engine"] == code_hashes(),
        "Engine does not match the measured version",
    )
    check(
        protocol["repeats"] >= 1 and protocol["workers"] >= 1,
        "Invalid experiment configuration",
    )
    build_meta = read(root / "build/build-protocol.json")
    check(build_meta["source_hashes"] == protocol["engine"], "Different build source")
    for k, path in (
        ("inventory", "inputs/inventory.json"),
        ("plan", "plan.json"),
        ("workload", "build/tasks.jsonl"),
    ):
        check(sha(root / path) == protocol[k + "_sha256"], path)
    check(
        build_meta["tasks_sha256"] == protocol["workload_sha256"]
        and build_meta["inventory_sha256"] == protocol["inventory_sha256"],
        "different build",
    )
    inputs = read(root / "inputs/inventory.json")
    scope = {}
    for f in inputs:
        for key, h in (
            ("java", "java_sha256"),
            ("raw_fsf", "raw_sha256"),
            ("fsf", "fsf_sha256"),
        ):
            if key in f:
                check(sha(root / "inputs" / f[key]) == f[h], f[key])
        for r in f["scenarios"]:
            key = f["program"], f"T{r['index']}"
            check(key not in scope, key)
            scope[key] = (f, r)
    tasks = read(root / "plan.json")
    check(
        len(scope) == protocol["tasks"] == len(tasks) == build_meta["tasks"],
        "task count",
    )
    check(
        {r["task"] for r in tasks} == {p.name for p in (root / "runs").glob("Task*")},
        "missing or extra task",
    )
    builds = lines(root / "build/tasks.jsonl")
    checked = {}
    for r, b in zip(tasks, builds, strict=True):
        key = (r["program"], r["scenario"])
        f, item = scope.pop(key)
        check((b["program_id"], b["scenario_id"]) == key and b["state"] == "compiled", key)
        check(
            b["category"] == r["category"] == f["category"]
            and b["testing"] == item["testing"]
            and b["defining"] == item["defining"],
            key,
        )
        check(
            b["raw_fsf_sha256"] == r["raw_sha256"] == f["raw_sha256"]
            and b["original_sha256"] == r["java_sha256"] == f["java_sha256"]
            and b["prepared_spec_sha256"] == f.get("fsf_sha256"),
            key,
        )
        if r["backend"] != "empty":
            check(
                sha(root / "predicates" / (r["task"] + ".java")) == r["predicate_sha256"],
                key,
            )
        for side in SIDES:
            path = root / "build" / b["relative_" + side]
            check(sha(path) == b[side + "_sha256"], path)
            if path not in checked:
                checked[path] = recount(path, b["method"])
                files = list((path.parent / "classes").rglob(b["java_class"] + ".class"))
                check(len(files) == 1 and sha(files[0]) == b[side + "_class_sha256"], path)
            check(b[side + "_metrics"] == checked[path], (key, side, "metrics"))
    check(not scope, "missing build")
    return tasks, builds, protocol


def validate_pair(r, b, x, i):
    tag = r["task"]
    order = list(SIDES)
    if (i + int(r["scenario"][1:])) % 2:
        order.reverse()
    check(
        x["task"] == tag
        and x["backend"] == r["backend"]
        and x["repeat"] == i
        and x["order"] == order
        and x["constructor"] == b["constructor_mode"],
        (tag, i, "identity"),
    )
    check(
        math.isfinite(x["construction_ms"])
        and x["construction_ms"] > 0
        and x["slice_total_ms"] == x["construction_ms"] + x["slice"]["verify_ms"],
        (tag, i, "construction"),
    )
    for side in SIDES:
        obs = x[side]
        check(obs["source_sha256"] == b[side + "_sha256"], (tag, i, side, "source"))
        check(
            obs["soundness"] in ("sound", "unsound", "inconclusive")
            and obs["completeness"] in ("complete", "incomplete", "inconclusive"),
            (tag, i, "verdict"),
        )
        check(
            all(math.isfinite(v) and v >= 0 for k, v in obs.items() if k.endswith("_ms"))
            and obs["verify_ms"] > 0
            and obs["jvm_inside_ms"] <= obs["jvm_wall_ms"],
            (tag, i, "clock"),
        )
        if r["backend"] == "empty":
            check(
                obs["admitted"] == 0 and all(obs[k] == "inconclusive" for k in VERDICTS),
                (tag, "empty"),
            )
        elif r["backend"] == "finite":
            check(0 < obs["admitted"] <= r["grid"], tag)
        elif obs.get("jvm_conflicts") or obs.get("invalid_certificate"):
            check(all(obs[k] == "inconclusive" for k in VERDICTS), tag)
    if r["backend"] == "finite":
        check(
            x["common_inputs"] == x["original"]["admitted"] == x["slice"]["admitted"]
            and x["different_observations"]
            == (x["original"]["trace_sha256"] != x["slice"]["trace_sha256"]),
            tag,
        )
    check(
        0 <= x["common_inputs"] <= min(x[s].get("admitted", x[s].get("replayed", 0)) for s in SIDES),
        tag,
    )


def task_summary(root, r, b, repeats):
    folder = root / "runs" / r["task"]
    pairs = lines(folder / "pairs.jsonl")
    check(len(pairs) == repeats, (r["task"], "missing observations"))
    report = {k: r[k] for k in ("task", "program", "category", "scenario", "backend")}
    report.update(constructor=b["constructor_mode"], testing=b["testing"], defining=b["defining"])
    flat = []
    for i, x in enumerate(pairs, 1):
        validate_pair(r, b, x, i)
        raw = dict(
            task=r["task"],
            repeat=i,
            first=x["order"][0],
            backend=r["backend"],
            construction_ms=x["construction_ms"],
            slice_total_ms=x["slice_total_ms"],
            common_inputs=x["common_inputs"],
            different_observations=x["different_observations"],
        )
        for side in SIDES:
            for k in (
                *VERDICTS,
                *PHASES.values(),
                "source_sha256",
                "jvm_wall_ms",
                "jvm_inside_ms",
                *COUNTS,
            ):
                raw[side + "_" + k] = x[side].get(k)
        flat.append(raw)
    for k in FIELDS:
        o, s = (b[side + "_metrics"][k] for side in SIDES)
        report["original_" + k] = o
        report["slice_" + k] = s
        report[k + "_pct"] = 100 * s / o if o else None
    report["construction_ms"] = fmean(x["construction_ms"] for x in pairs)
    for side in SIDES:
        evidence = json.loads(gzip.decompress((folder / (side + ".json.gz")).read_bytes()))
        check(
            evidence["stats"]
            == {k: v for k, v in pairs[0][side].items() if k not in ("verify_ms", "source_sha256")},
            (r["task"], "first witness"),
        )
        for k in VERDICTS:
            statuses = {x[side][k] for x in pairs}
            report[side + "_" + k] = next(iter(statuses)) if len(statuses) == 1 else "unstable"
        for k in COUNTS:
            report[side + "_" + k] = sum(int(x[side].get(k, 0)) for x in pairs)
        for phase, key in PHASES.items():
            values = [
                x["slice_total_ms"] if phase == "total" and side == "slice" else x[side][key]
                for x in pairs
            ]
            report[f"{side}_{phase}_ms"] = fmean(values)
            report[f"{side}_{phase}_variance"] = variance(values) if repeats > 1 else None
        report[side + "_verify_ms"] = fmean(x[side]["verify_ms"] for x in pairs)
        report[side + "_jvm_wall_ms"] = fmean(x[side]["jvm_wall_ms"] for x in pairs)
        report[side + "_unitemized_ms"] = report[side + "_total_ms"] - sum(
            report[f"{side}_{k}_ms"] for k in PHASES if k != "total"
        )
    for phase in PHASES:
        den = report[f"original_{phase}_ms"]
        report[phase + "_ratio"] = report[f"slice_{phase}_ms"] / den if den else None
    report["both_definite"] = all(
        report[s + "_" + k] not in ("inconclusive", "unstable") for s in SIDES for k in VERDICTS
    )
    report["common_inputs"] = sum(x["common_inputs"] for x in pairs)
    report["differing_pairs"] = sum(x["different_observations"] for x in pairs)
    return report, flat


def aggregate(rows):
    n = len(rows)
    programs = len(set(r["program"] for r in rows))
    definite = [r for r in rows if r["both_definite"]]
    equal = {k: sum(r["original_" + k] == r["slice_" + k] for r in definite) for k in VERDICTS}
    preserved = sum(all(r["original_" + k] == r["slice_" + k] for k in VERDICTS) for r in definite)
    g = dict(
        programs=programs,
        tasks=n,
        avg_fsf=n / programs,
        both_definite=len(definite),
        inconclusive=n - len(definite),
        conclusive_preservation_pct=100 * preserved / n,
        preserved=preserved,
        construction_ms=fmean(r["construction_ms"] for r in rows),
        faster=sum(r["total_ratio"] < 1 for r in rows),
        differing_pairs=sum(r["differing_pairs"] for r in rows),
        common_inputs=sum(r["common_inputs"] for r in rows),
    )
    for k in VERDICTS:
        g[k + "_agreement_pct"] = 100 * equal[k] / len(definite) if definite else None
    for side in SIDES:
        for k in COUNTS:
            g[side + "_" + k] = sum(r[side + "_" + k] for r in rows)
        for phase in PHASES:
            prefix = side + "_" + phase
            g[prefix + "_mean_ms"] = fmean(r[prefix + "_ms"] for r in rows)
            vs = [r[prefix + "_variance"] for r in rows]
            g[prefix + "_pooled_sd_ms"] = math.sqrt(fmean(vs)) if None not in vs else None
        for metric in ("verify_ms", "jvm_wall_ms", "unitemized_ms"):
            g[side + "_" + metric] = fmean(r[side + "_" + metric] for r in rows)
    for k in [*(p + "_ratio" for p in PHASES), *(k + "_pct" for k in FIELDS)]:
        defined = [r[k] for r in rows if r[k] is not None]
        g[k] = fmean(defined) if defined else None
        g[k + "_n"] = len(defined)
    g["ratio_of_means"] = g["slice_total_mean_ms"] / g["original_total_mean_ms"]
    g["saving_ms"] = g["original_total_mean_ms"] - g["slice_total_mean_ms"]
    return g


def bootstrap(rows):
    clusters = defaultdict(list)
    for r in rows:
        clusters[r["program"]].append(r)
    units = [
        (
            len(v),
            sum(x["original_total_ms"] - x["slice_total_ms"] for x in v),
            sum(x["total_ratio"] for x in v),
        )
        for v in clusters.values()
    ]
    rng = random.Random(0)
    savings, ratios = [], []
    for _ in range(2000):
        n, delta, ratio = map(sum, zip(*(rng.choice(units) for _ in units)))
        savings.append(delta / n)
        ratios.append(ratio / n)
    savings.sort()
    ratios.sort()
    return dict(
        mean_paired_saving_ms=fmean(r["original_total_ms"] - r["slice_total_ms"] for r in rows),
        paired_saving_ci_low_ms=savings[50],
        paired_saving_ci_high_ms=savings[1950],
        mean_task_total_ratio=fmean(r["total_ratio"] for r in rows),
        task_ratio_ci_low=ratios[50],
        task_ratio_ci_high=ratios[1950],
    )


def summarize(root):
    tasks, builds, protocol = verify_inventory(root)
    results = []
    observations = []
    for r, b in zip(tasks, builds, strict=True):
        task, records = task_summary(root, r, b, protocol["repeats"])
        results.append(task)
        observations.extend(records)
    groups = {}
    for label in list(dict.fromkeys(t["category"] for t in tasks)) + ["Overall"]:
        groups[label] = aggregate([r for r in results if label == "Overall" or r["category"] == label])
    scopes = {"nonempty": [r for r in results if r["backend"] != "empty"]}
    scopes.update(
        {
            k: [r for r in results if r["backend"] == k]
            for k in sorted(set(x["backend"] for x in results))
        }
    )
    dist = Counter(tuple(r[s + "_" + k] for s in SIDES for k in VERDICTS) for r in results)
    intervals = bootstrap(results)
    summary = dict(
        version=protocol["version"],
        repeats=protocol["repeats"],
        pairs=len(observations),
        groups=groups,
        subsets={name: aggregate(rows) for name, rows in scopes.items() if rows},
        bootstrap=dict(
            program_clusters=groups["Overall"]["programs"],
            seed=0,
            draws=2000,
            **intervals,
        ),
        paired_verdicts={"/".join(k): v for k, v in dist.items()},
        unstable_tasks=sum(
            any(r[s + "_" + k] == "unstable" for s in SIDES for k in VERDICTS) for r in results
        ),
        first_pair_traces=dict(
            Counter(
                x[s].get("additional_trace", "n/a")
                for r in tasks
                for x in [lines(root / "runs" / r["task"] / "pairs.jsonl")[0]]
                for s in SIDES
            )
        ),
        identical_sources=sum(b["slice_sha256"] == b["original_sha256"] for b in builds),
        observation_units="common_inputs and event counts sum over all repetitions. Clocks and ratios are task means. Unused phases have no ratio if original time is zero.",
    )
    reports = root / "report"
    reports.mkdir(exist_ok=True)
    csv_file(reports / "tasks.csv", results)
    csv_file(reports / "pairs.csv", observations)
    csv_file(reports / "groups.csv", [dict(category=k, **g) for k, g in groups.items()])
    csv_file(
        reports / "inconclusive.csv",
        [x for x in results if not x["both_definite"]] or [],
        fields=results[0].keys(),
    )
    dump(reports / "summary.json", summary)
    g = groups["Overall"]
    print(
        f"{g['programs']} programs, {g['tasks']} tasks, {len(observations)} pairs. "
        f"{g['preserved']} definite and preserved, {g['inconclusive']} inconclusive. "
        f"Original {g['original_total_mean_ms']:.3f} ms, slice including construction {g['slice_total_mean_ms']:.3f} ms, "
        f"mean task ratio {g['total_ratio']:.6f}. Reports in {reports}"
    )
    return summary

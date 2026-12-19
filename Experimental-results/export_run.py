import argparse
import csv
import gzip
import hashlib
import json
import math
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent
METRICS = ("loc", "executable_statements", "cyclomatic_complexity")
SIDES = ("original", "slice")
PHASES = {
    "dynamic": "dynamic_execution_ms",
    "path_derivation": "path_derivation_ms",
    "smt": "smt_solving_ms",
    "total": "total_ms",
}


def check(ok, case):
    if not ok:
        raise ValueError(case)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def csv_rows(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def write_csv(path, rows):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "wt", encoding="utf-8", newline="") as stream:
        w = csv.DictWriter(stream, rows[0], lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def write_lines(path, rows):
    with path.open("w", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, allow_nan=False, separators=(",", ":")) + "\n")


def read_lines(p):
    return [json.loads(s) for s in p.read_bytes().splitlines()]


def ledger(pair, side):
    x = pair[side]
    tag = pair["task"], pair["repeat"], side
    construction = pair["construction_ms"] if side == "slice" else 0.0
    pdg = x["pdg_ms"]
    check(0 <= pdg <= construction, tag)
    check(x["start_ns"] <= x["verify_start_ns"] <= x["verify_end_ns"] <= x["end_ns"], tag)
    check((x["end_ns"] - x["start_ns"]) / 1e6 == x["total_ms"] == pair[side + "_total_ms"], tag)
    check((x["verify_end_ns"] - x["verify_start_ns"]) / 1e6 == x["verify_ms"], tag)
    if side == "slice":
        check((pair["construction_end_ns"] - x["start_ns"]) / 1e6 == construction, tag)
        check(pair["construction_end_ns"] <= x["verify_start_ns"], tag)
    base_path = x["gross_path_ms"] - x.get("replay_derivation_ms", 0)
    times = dict(
        pdg=pdg,
        other_construction=construction - pdg,
        verifier_execution=x["gross_dynamic_ms"] - x["jvm_inside_ms"],
        replay_concrete=x["extra_concrete_ms"],
        jvm_execution_trace=x["jvm_execution_ms"],
        verifier_path=base_path,
        replay_path_and_checks=x["path_derivation_ms"] - base_path,
        verifier_solver=x["smt_solving_ms"] - x.get("prefix_solver_ms", 0),
        additional_solver=x.get("prefix_solver_ms", 0),
        query_transport=x["query_transport_ms"],
        jvm_instrumentation=x["jvm_transform_ms"],
        jvm_other_inside=x["jvm_inside_ms"] - x["jvm_transform_ms"] - x["jvm_execution_ms"],
        jvm_outside=x["jvm_wall_ms"] - x["jvm_inside_ms"],
        evidence_json=x["evidence_json_ms"],
        route_overhead=x["route_overhead_ms"],
    )
    times["remaining"] = x["total_ms"] - math.fsum(times.values())
    check(all(math.isfinite(v) and v >= -1e-6 for v in times.values()), (tag, times))
    check(
        math.isclose(
            times["verifier_execution"] + times["replay_concrete"] + times["jvm_execution_trace"],
            x["dynamic_execution_ms"],
            abs_tol=1e-7,
        ),
        tag,
    )
    return dict(
        task=pair["task"],
        iteration=pair["repeat"],
        side=side,
        start_ms=x["start_ns"] / 1e6,
        end_ms=x["end_ns"] / 1e6,
        start_ns=x["start_ns"],
        end_ns=x["end_ns"],
        **times,
    )


def write_measurements(study, out):
    root = study / "runs"
    protocol = json.loads((root / "protocol.json").read_bytes())
    finish = json.loads((root / "finish.json").read_bytes())
    check(not finish["failures"], "Incomplete study")
    check(digest((study / "plan.json").read_bytes()) == protocol["plan_sha256"], "Plan")
    check(digest((study / "build/tasks.jsonl").read_bytes()) == protocol["workload_sha256"], "Build")
    for name, checksum in protocol["engine"].items():
        check(digest((ROOT.parent / "Tool/fsf_tool" / name).read_bytes()) == checksum, name)
    repeats = protocol["repeats"]
    observations = []
    clocks = []
    verdicts = []
    tasks = []
    table = csv_rows(ROOT / "task_manifest.csv")
    programs = {r["program_id"]: r for r in csv_rows(ROOT / "program_manifest.csv")}
    for m, b, plan in zip(
        table,
        read_lines(study / "build/tasks.jsonl"),
        json.loads((study / "plan.json").read_bytes()),
        strict=True,
    ):
        tag = m["run_task"]
        ids = {k: m[k] for k in ("task_id", "run_task", "category", "program_id", "scenario_id")}
        p = programs[m["program_id"]]
        check(plan["task"] == tag and plan["scenario"] == b["scenario_id"] == m["scenario_id"], tag)
        check(plan["program"] == b["program_id"] == p["java_file"].split("/", 1)[1], tag)
        check(p["release_java_sha256"] == plan["java_sha256"] == b["original_sha256"], tag)
        check(p["spec_sha256"] == plan["raw_sha256"] == b["raw_fsf_sha256"], tag)
        check(m["release_slice_sha256"] == b["slice_sha256"], tag)
        check(
            m["backend"] == plan["backend"] and m["compile_status"] == b["state"] == "compiled", tag
        )
        for k in METRICS:
            check(
                int(m["original_" + k]) == b["original_metrics"][k]
                and int(m["fsf_slice_" + k]) == b["slice_metrics"][k],
                tag,
            )
        m["measured_slice_sha256"] = b["slice_sha256"]
        trials = read_lines(root / tag / "pairs.jsonl")
        check([x["repeat"] for x in trials] == list(range(1, repeats + 1)), tag)
        verdict = dict(**ids, backend=plan["backend"])
        for side in SIDES:
            for field in ("soundness", "completeness"):
                states = {x[side][field] for x in trials}
                verdict[side + "_" + field] = next(iter(states)) if len(states) == 1 else "unstable"
            for field in ("paths", "replayed", "prefix_unknown", "prefix_checks", "jvm_conflicts"):
                m[side + "_" + field] = sum(x[side].get(field, 0) for x in trials)
            evidence = gzip.decompress((root / tag / (side + ".json.gz")).read_bytes())
            check(digest(evidence) == trials[0][side]["evidence_sha256"], tag)
        definite = int(
            all(
                verdict[side + "_" + field] in permitted
                for side in SIDES
                for field, permitted in (
                    ("soundness", ("sound", "unsound")),
                    ("completeness", ("complete", "incomplete")),
                )
            )
        )
        verdict["definite"] = definite
        verdict["reason"] = (
            None
            if definite
            else "EMPTY_T_WITHIN_BOUNDS" if plan["backend"] == "empty" else "UNSETTLED_VERDICT"
        )
        for field in ("soundness", "completeness"):
            verdict[field + "_agree"] = (
                int(verdict["original_" + field] == verdict["slice_" + field]) if definite else None
            )
        verdicts.append(verdict)
        m["common_inputs"] = sum(x["common_inputs"] for x in trials)
        m["differing_pairs"] = sum(int(x["different_observations"]) for x in trials)
        tasks.append(m)
        for trial in trials:
            check(
                trial["task"] == tag
                and set(trial["order"]) == set(SIDES)
                and trial["backend"] == plan["backend"],
                tag,
            )
            check(
                trial["original"]["source_sha256"] == b["original_sha256"]
                and trial["slice"]["source_sha256"] == b["slice_sha256"],
                tag,
            )
            first, last = trial["order"]
            check(trial[first]["end_ns"] <= trial[last]["start_ns"], tag)
            r = dict(**ids, repeat=trial["repeat"], first=first)
            for phase, field in PHASES.items():
                for side in SIDES:
                    r[side + "_" + phase + "_ms"] = trial[side][field]
            r.update(
                construction_ms=trial["construction_ms"], slice_verify_ms=trial["slice"]["verify_ms"]
            )
            for side in SIDES:
                r[side + "_unitemized_ms"] = trial[side]["total_ms"] - sum(
                    trial[side][PHASES[k]] for k in ("dynamic", "path_derivation", "smt")
                )
                r[side + "_route_overhead_ms"] = trial[side]["route_overhead_ms"]
                clocks.append(ledger(trial, side))
            r["rq3_definite_pair"] = definite
            observations.append(r)
    check(len(tasks) == protocol["tasks"] and len(observations) == len(tasks) * repeats, "Trials")
    write_lines(out / "timing_raw.jsonl", observations)
    write_csv(out / "clock_routes.csv.gz", clocks)
    write_csv(out / "task_manifest.csv", tasks)
    write_lines(out / "verdicts.jsonl", verdicts)
    print(
        len(tasks),
        "tasks,",
        len(observations),
        "paired trials,",
        Counter(x["reason"] or "definite" for x in verdicts),
    )


def size_records(tasks, static, dynamic):
    for m, s, d in zip(tasks, static, dynamic, strict=True):
        ids = {
            k: m[k]
            for k in (
                "task_id",
                "run_task",
                "category",
                "program_id",
                "scenario_id",
                "baseline_task",
            )
        }
        for field in ("task_id", "run_task", "baseline_task"):
            check(m[field] == s[field] == d[field], (field, m["run_task"]))
        check(
            m["compile_status"]
            == s["default_compile_status"]
            == s["extended_compile_status"]
            == d["projection"]
            == "compiled",
            m["task_id"],
        )
        r = dict(
            **ids,
            slicer4j_status=d["projection"],
            slicer4j_origin=d["trace_kind"],
            slicer4j_replay_status=d["replay_status"],
            observations=int(d["tested"]),
            javaslicer_differences=(
                int(s["default_differences"]) if s["default_differences"] else None
            ),
            slicer4j_differences=int(d["differences"]) if d["differences"] else None,
        )
        for k in METRICS:
            for prefix, row, source in (
                ("original_", m, "original_"),
                ("fsf_table2_slice_", m, "fsf_slice_"),
                ("javaslicer_table2_slice_", s, "default_slice_"),
                ("slicer4j_table2_slice_", d, "slice_"),
            ):
                r[prefix + k] = int(row[source + k])
        yield r


def task_times(raw):
    from statistics import fmean, stdev
    from itertools import groupby

    for _, records in groupby(raw, lambda r: r["task_id"]):
        rows = list(records)
        r = {k: rows[0][k] for k in ("task_id", "run_task", "category", "program_id", "scenario_id")}
        r["trials"] = len(rows)
        for phase in PHASES:
            for side in SIDES:
                k = side + "_" + phase + "_ms"
                vals = [z[k] for z in rows]
                r[k] = fmean(vals)
                r[k[:-3] + "_sd_ms"] = stdev(vals) if len(vals) > 1 else None
            a = r["original_" + phase + "_ms"]
            r[phase + "_ratio"] = r["slice_" + phase + "_ms"] / a if a else None
        r["saving_ms"] = r["original_total_ms"] - r["slice_total_ms"]
        r["construction_ms"] = fmean(z["construction_ms"] for z in rows)
        yield r


def views(tasks, programs, builds, verdicts, followup):
    by_program = {r["program_id"]: r for r in programs}
    by_task = {r["run_task"]: r for r in followup}
    check(len(by_task) == len(followup), "Duplicate follow-up")
    indices = []
    results = []
    extended = []
    for i, (m, b, v) in enumerate(zip(tasks, builds, verdicts, strict=True), 1):
        p = by_program[m["program_id"]]
        tag = m["run_task"]
        check(
            m["task_id"] == v["task_id"]
            and m["scenario_id"] == b["scenario_id"] == v["scenario_id"],
            tag,
        )
        check(
            b["original_sha256"] == p["release_java_sha256"]
            and b["slice_sha256"] == m["release_slice_sha256"],
            tag,
        )
        index = dict(
            task_id=m["task_id"],
            program_id=m["program_id"],
            java_file=p["java_file"],
            method=b["method"],
            fsf_file=p["fsf_file"],
            scenario_id=b["scenario_id"],
            testing_id=b["scenario_id"],
            defining_id="D" + b["scenario_id"][1:],
            testing_condition=b["testing"],
            defining_condition=b["defining"],
            result_record=f"verdicts.jsonl#L{i}",
            run_task=tag,
            baseline_task=m["baseline_task"],
        )
        indices.append(index)
        details = by_task.pop(tag, None)
        check(bool(details) == (v["backend"] == "empty"), tag)
        if details:
            check(not v["definite"] and v["reason"] == "EMPTY_T_WITHIN_BOUNDS", tag)
            for left, right in (
                ("scenario", "scenario_id"),
                ("program", "program_id"),
                ("testing", "testing"),
                ("defining", "defining"),
                ("method", "method"),
                ("original_sha256", "original_sha256"),
                ("slice_sha256", "slice_sha256"),
            ):
                check(details[left] == b[right], (tag, left))
            extended.append(
                dict(
                    task_id=m["task_id"],
                    category=m["category"],
                    reason=v["reason"],
                    run_task=tag,
                    scenario_id=m["scenario_id"],
                    method=b["method"],
                    testing_condition=b["testing"],
                    typed_bounds=p["typed_bounds"],
                    minimum_radius=int(details["minimum_radius"]),
                    expanded_witness=details["witness"],
                    expanded_check=details["status"],
                    proof_method=details["original_method"],
                    jvm_T_checks=int(details["jvm_T_checks"]),
                    outcome_pairs=int(details["outcome_pairs"]),
                    result_record=index["result_record"],
                    expanded_record="Domain-verification/checks.csv#L" + str(len(extended) + 2),
                )
            )
        results.append(
            dict(
                **v,
                follow_up_domain="Java int" if details else None,
                follow_up_method=details["original_method"] if details else None,
                follow_up_result=details["status"] if details else None,
            )
        )
    check(not by_task, "Unmapped follow-up")
    return {"experiment_task_mapping": indices, "diagnostics_22": extended, "rq3": results}


def export(study, base, out, domains=None):
    write_measurements(study, out)
    programs = csv_rows(ROOT / "program_manifest.csv")
    for p in programs:
        p["measured_java_sha256"] = digest((ROOT.parent / p["java_file"]).read_bytes())
        check(p["release_java_sha256"] == p["measured_java_sha256"], p["java_file"])
        check(digest((ROOT.parent / p["fsf_file"]).read_bytes()) == p["spec_sha256"], p["fsf_file"])
    write_csv(out / "program_manifest.csv", programs)
    static = csv_rows(base / "tasks.csv" if base else ROOT / "FSF-Slicer-JavaSlicer/tasks.csv")
    dynamic = csv_rows(
        base / "current_inputs.csv" if base else ROOT / "FSF-Slicer-Baseline/current_inputs.csv"
    )
    tasks = csv_rows(out / "task_manifest.csv")
    write_lines(out / "rq1.jsonl", size_records(tasks, static, dynamic))
    write_csv(out / "task_means.csv", list(task_times(read_lines(out / "timing_raw.jsonl"))))

    if domains:
        sheets = views(
            tasks,
            programs,
            read_lines(study / "build/tasks.jsonl"),
            read_lines(out / "verdicts.jsonl"),
            csv_rows(domains / "checks.csv"),
        )
        for name, rows in sheets.items():
            write_lines(out / (name + ".jsonl"), rows)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--study", type=Path, required=True)
    parser.add_argument("--baselines", type=Path)
    parser.add_argument("--domains", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    export(args.study, args.baselines, args.out, args.domains)


if __name__ == "__main__":
    main()

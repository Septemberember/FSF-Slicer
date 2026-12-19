import concurrent.futures as futures
import datetime
import gzip
import hashlib
import importlib.metadata
import json
import os
import platform
import random
import subprocess
import tempfile
from pathlib import Path
from time import perf_counter_ns as now

import z3

from .. import TOOL_NAME
from . import constructor
from .compile import compile_all
from .inputs import HERE, check, code_hashes, dump, lines, read, sha
from .replay import route


def prepare(root, classes, workers, repeats, budget):
    inputs = root / "inputs"
    build = root / "build"
    plan = read(root / "plan.json")
    meta = read(build / "build-protocol.json")
    check(meta["source_hashes"] == code_hashes(), "Source changed since build")
    check(sha(inputs / "inventory.json") == meta["inventory_sha256"], "inventory")
    check(sha(build / "tasks.jsonl") == meta["tasks_sha256"], "builds")
    source = {e["program"]: e for e in read(inputs / "inventory.json")}
    table = {(r["program_id"], r["scenario_id"]): r for r in lines(build / "tasks.jsonl")}
    check(len(plan) == len(table) == meta["tasks"], "cohort")
    compile_all(root, build, classes)
    bins = read(classes / "classes.json")
    items = []
    for r in plan:
        f = source[r["program"]]
        k = (r["program"], r["scenario"])
        construction = table[k]
        code = bins[r["task"]]
        check(
            code["original"]["sha256"] == construction["original_sha256"] == f["java_sha256"],
            k,
        )
        check(code["slice"]["sha256"] == construction["slice_sha256"], k)
        check(r["raw_sha256"] == construction["raw_fsf_sha256"] == f["raw_sha256"], k)
        check(construction["state"] == "compiled", k)
        items.append((root, classes, f, r, code, repeats, budget))
    random.Random(2026).shuffle(items)
    protocol = dict(
        tool=TOOL_NAME,
        started=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        os=platform.platform(),
        cpu_count=os.cpu_count(),
        python=platform.python_version(),
        dependencies={package: importlib.metadata.version(package) for package in ("javalang","PyYAML","z3-solver","six","setuptools")},
        clock="perf_counter_ns",
        route_scope="source_check_construction_verification",
        domain_radius=500,
        solver_timeout_ms=10000,
        solver_seed=0,
        max_paths=128,
        max_loop_iterations=128,
        precheck_timeout_ms=2000,
        z3=z3.get_version_string(),
        java=subprocess.check_output(
            ["java", "-version"], text=True, stderr=subprocess.STDOUT
        ).strip(),
        workers=workers,
        repeats=repeats,
        optional_queries=budget,
        validation_mode="path_witnesses" if budget == 0 else "path_witnesses_and_probes",
        shuffle_seed=2026,
        pythonhashseed=os.getenv("PYTHONHASHSEED"),
        engine=code_hashes(),
        tasks=len(items),
        inventory_sha256=sha(inputs / "inventory.json"),
        plan_sha256=sha(root / "plan.json"),
        workload_sha256=sha(build / "tasks.jsonl"),
        compiler_driver_sha256=sha(HERE / "RunJava.java"),
    )
    return items, protocol


def run_task(job):
    root, classes, f, row, code, repeats, budget = job
    tag = row["task"]
    base = root / "inputs"
    original = base / f["java"]
    prepared = constructor.prepare(f, base, row["scenario"])
    dest = root / "runs" / tag
    dest.mkdir(exist_ok=False)
    with tempfile.TemporaryDirectory() as temp, (dest / "pairs.jsonl").open("x") as log:
        output = Path(temp) / (row["name"] + ".java")
        for rep in range(1, repeats + 1):
            sig = {}
            paths = dict(original=original, slice=output)
            order = list(paths)
            if (rep + int(row["scenario"][1:])) % 2:
                order.reverse()
            result = dict(task=tag, repeat=rep, order=order, backend=row["backend"])
            for side in order:
                clocks = dict(pdg_ms=0.0, pdg_calls=0)
                start = now()
                if side == "slice":
                    built = constructor.construct(*prepared, output_path=output, clocks=clocks)
                    result["construction_end_ns"] = now()
                    result["construction_ms"] = (result["construction_end_ns"] - start) / 1e6
                    result["constructor"] = built.mode
                actual = sha(paths[side])
                check(
                    actual == code[side]["sha256"],
                    (tag, side, "source hash does not match compilation"),
                )
                values, encoded = route(
                    classes, code[side]["entry"], row, paths[side], f, base, budget, clocks
                )
                end = now()
                values["start_ns"] = start
                values["end_ns"] = end
                values["total_ms"] = (end - start) / 1e6
                elapsed = result["construction_ms"] if side == "slice" else 0.0
                values["route_overhead_ms"] = values["total_ms"] - elapsed - values["verify_ms"]
                values["source_sha256"] = actual
                values["evidence_sha256"] = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
                result[side] = values
                if rep == 1:
                    with gzip.open(
                        dest / (side + ".json.gz"),
                        "wt",
                        encoding="utf-8",
                        compresslevel=4,
                    ) as out:
                        out.write(encoded)
                if row["backend"] == "finite":
                    sig[side] = values["trace_sha256"]
                else:
                    data = json.loads(encoded)["evidence"]
                    sig[side] = {
                        json.dumps(w["input"], sort_keys=True): w["actual"]
                        for w in data.get("witnesses", [])
                    }
            if row["backend"] == "finite":
                result["common_inputs"] = result["original"]["admitted"]
                result["different_observations"] = sig["original"] != sig["slice"]
            else:
                shared = set(sig["original"]) & set(sig["slice"])
                result["common_inputs"] = len(shared)
                result["different_observations"] = any(
                    sig["original"][x] != sig["slice"][x] for x in shared
                )
            result["slice_total_ms"] = result["slice"]["total_ms"]
            result["original_total_ms"] = result["original"]["total_ms"]
            print(
                json.dumps(result, allow_nan=False, separators=(",", ":")),
                file=log,
                flush=True,
            )
    return tag


def measure(root, workers, repeats, budget):
    check(os.environ.get("PYTHONHASHSEED") == "0", "Set PYTHONHASHSEED=0 before starting")
    destination = root / "runs"
    destination.mkdir(exist_ok=False)
    with tempfile.TemporaryDirectory() as tmp:
        items, protocol = prepare(root, Path(tmp) / "classes", workers, repeats, budget)
        dump(destination / "protocol.json", protocol)
        failures = {}
        with futures.ProcessPoolExecutor(max_workers=workers) as pool:
            jobs = {pool.submit(run_task, item): item[3]["task"] for item in items}
            for i, fut in enumerate(futures.as_completed(jobs), 1):
                try:
                    fut.result()
                except Exception as exc:
                    failures[jobs[fut]] = repr(exc)
                    print("ERROR", jobs[fut], repr(exc)[:300], flush=True)
                if i % 25 == 0 or i == len(jobs):
                    print(
                        datetime.datetime.now().isoformat(timespec="seconds"),
                        i,
                        len(jobs),
                        len(failures),
                        "failed",
                        flush=True,
                    )
        dump(
            destination / "finish.json",
            dict(
                failures=failures,
                stopped=datetime.datetime.now(datetime.timezone.utc).isoformat(),
            ),
        )
        check(not failures, failures)
        check(code_hashes() == protocol["engine"], "Source changed during measurement")

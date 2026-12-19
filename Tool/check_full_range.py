import argparse
import csv
import hashlib
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import z3
from fsf_tool.corpus.finite import raw_spec, Unsupported
from fsf_tool.errors import FSFToolError
from fsf_tool.java_frontend import parse_java
from fsf_tool.models import AnalysisConfig, FSFSpec, VariableSpec
from fsf_tool.tbfv import TBFVEngine


def checksum(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def evaluate(path, spec_path, row):
    prog = parse_java(path, row["method"])
    if not prog.parameters or any(t != "int" for t in prog.parameters.values()):
        raise ValueError("Expected a nonempty integer signature")
    raw, sc = raw_spec(prog, spec_path, row["scenario_id"], 2**31)
    inputs = {
        k: VariableSpec(k, v.type, -(2**31), 2**31 - 1) for k, v in raw.inputs.items()
    }
    outputs = {
        k: VariableSpec(k, v.type, source=v.source) for k, v in raw.outputs.items()
    }
    cfg = AnalysisConfig(default_int_min=-(2**31), default_int_max=2**31 - 1)
    engine = TBFVEngine(prog, FSFSpec(prog.method_name, inputs, outputs, [sc], cfg))
    try:
        r = engine.verify(sc)
    except (Unsupported, FSFToolError, z3.Z3Exception, NotImplementedError) as ex:
        return dict(
            soundness="inconclusive",
            completeness="inconclusive",
            coverage="unknown",
            paths=0,
            detail=type(ex).__name__ + " " + str(ex),
        )
    return dict(
        soundness=r.soundness.status,
        completeness=r.completeness.status,
        coverage=r.coverage,
        paths=len(r.paths),
        detail=" | ".join(
            dict.fromkeys([r.soundness.reason, r.completeness.reason, *r.warnings])
        ),
    )


def pair(job):
    study, dataset, entry, b = job
    source = dataset / b["program_id"]
    spec = source.with_suffix(".fsf.txt")
    target = study / "build" / b["relative_slice"]
    if (
        (entry["program"], entry["scenario"]) != (b["program_id"], b["scenario_id"])
        or checksum(source) != b["original_sha256"]
        or checksum(target) != b["slice_sha256"]
        or checksum(spec) != b["raw_fsf_sha256"]
    ):
        raise ValueError(entry["task"])
    out = dict(
        run_task=entry["task"],
        category=b["category"],
        program=b["program_id"],
        scenario=b["scenario_id"],
        minimum=-(2**31),
        maximum=2**31 - 1,
    )
    sides = [evaluate(x, spec, b) for x in (source, target)]
    for prefix, values in zip(("original", "slice"), sides):
        for k, v in values.items():
            out[prefix + "_" + k] = v

    def verdict(obj):
        return obj["soundness"] in ("sound", "unsound") and obj["completeness"] in (
            "complete",
            "incomplete",
        )

    if all(map(verdict, sides)):
        same = all(sides[0][k] == sides[1][k] for k in ("soundness", "completeness"))
        out["pair"] = "definite_match" if same else "definite_mismatch"
    else:
        out["pair"] = (
            "one_definite" if any(map(verdict, sides)) else "both_inconclusive"
        )
    print(out["run_task"], out["pair"], flush=True)
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--study", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--dataset",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "FSF-Slicer-Dataset",
    )
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    p = json.loads((args.study / "plan.json").read_bytes())
    builds = list(
        map(json.loads, (args.study / "build/tasks.jsonl").read_bytes().splitlines())
    )
    jobs = [
        (args.study, args.dataset, x, b)
        for x, b in zip(p, builds, strict=True)
        if x["backend"] == "empty"
    ]
    if not jobs:
        print("No empty domains.")
        return
    with ProcessPoolExecutor(max_workers=args.workers, max_tasks_per_child=1) as pool:
        rows = list(pool.map(pair, jobs))
    with args.out.open("x", encoding="utf-8", newline="") as stream:
        w = csv.DictWriter(stream, fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(rows)
    print(dict(Counter(r["pair"] for r in rows)))


if __name__ == "__main__":
    main()

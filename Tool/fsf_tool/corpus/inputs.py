import hashlib
import json
import math
import os
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from pathlib import Path

import yaml
import z3

from fsf_tool.dataset import load_text_spec, read_text_scenarios
from fsf_tool.errors import FSFToolError
from fsf_tool.expression import (
    ExpressionEngine,
    domain_constraint,
    effective_bounds,
    make_symbol,
)
from fsf_tool.java_frontend import parse_java
from fsf_tool.models import TYPE_LIMITS, AnalysisConfig, FSFSpec, VariableSpec
from fsf_tool.support import support_issues
from fsf_tool.validation import validate_fsf

from .finite import BOX, build_spec, raw_spec, safe_program

HERE = Path(__file__).resolve().parent
TOOL = HERE.parent


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def check(cond, message):
    if not cond:
        raise ValueError(str(message))


def dump(path, obj):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + "\n")


def read(path):
    return json.loads(path.read_bytes())


def lines(path):
    return [json.loads(row) for row in path.read_bytes().splitlines()]


def code_hashes():
    files = [*TOOL.glob("*.py"), *HERE.glob("*.py"), *HERE.glob("*.java")]
    return {p.relative_to(TOOL).as_posix(): sha(p) for p in sorted(files)}


def prepare(dataset, output, bound):
    output.mkdir(parents=True, exist_ok=True)
    inventory, translated = [], 0
    for source in sorted(dataset.rglob("*.java")):
        relative = source.relative_to(dataset)
        raw = source.with_suffix(".fsf.txt")
        record = {
            "category": relative.parts[0].removesuffix("3"),
            "program": relative.as_posix(),
            "java": os.path.relpath(source, output),
            "java_sha256": sha(source),
            "raw_fsf": os.path.relpath(raw, output),
            "scenarios": [],
        }
        inventory.append(record)
        try:
            record["raw_sha256"] = sha(raw)
            record["scenarios"] = [asdict(row) for row in read_text_scenarios(raw)]
            spec = load_text_spec(source, raw)
            spec.config.default_int_min, spec.config.default_int_max = -bound, bound
            for var in spec.inputs.values():
                if var.type in TYPE_LIMITS and var.type != "char":
                    lo, hi = TYPE_LIMITS[var.type]
                    var.minimum, var.maximum = max(-bound, lo), min(bound, hi)
                elif var.type == "double":
                    var.minimum, var.maximum = -bound, bound
            dest = output / "specs" / relative.with_suffix(".fsf.yaml")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(yaml.safe_dump(spec.to_dict(), sort_keys=False), encoding="utf-8")
            record.update(fsf=str(dest.relative_to(output)), fsf_sha256=sha(dest))
            translated += 1
        except (OSError, ValueError, FSFToolError) as exc:
            record["error"] = str(exc)
    if not inventory:
        raise ValueError(f"No Java sources found under {dataset}")
    (output / "inventory.json").write_text(
        json.dumps(inventory, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    print(
        f"{len(inventory)} programs, {sum(len(r['scenarios']) for r in inventory)} scenarios, {translated} families translated."
    )


def checked(path, expected):
    if sha(path) != expected:
        raise ValueError(f"Input hash changed: {path}")
    return path


def inputs_for(entry, base, bound):
    if entry.get("fsf"):
        spec = FSFSpec.load(checked(base / entry["fsf"], entry["fsf_sha256"]))
        return spec.inputs, spec.config
    program = parse_java(base / entry["java"])
    if len([m for m in program.class_decl.methods if m.name != "main"]) != 1:
        raise ValueError("Raw specification requires a unique target.")
    variables = {}
    for name, kind in program.parameters.items():
        lo, hi = (None, None)
        if kind in TYPE_LIMITS and kind != "char":
            jlo, jhi = TYPE_LIMITS[kind]
            lo, hi = max(-bound, jlo), min(bound, jhi)
        elif kind == "double":
            lo, hi = -bound, bound
        variables[name] = VariableSpec(name, kind, lo, hi)
    return variables, AnalysisConfig(default_int_min=-bound, default_int_max=bound)


def audit(inventory, output, bound, timeout_ms):
    base = inventory.resolve().parent
    output.mkdir(parents=True, exist_ok=True)
    rows = []
    for entry in json.loads(inventory.read_bytes()):
        checked(base / entry["java"], entry["java_sha256"])
        checked(base / entry["raw_fsf"], entry["raw_sha256"])
        for s in entry["scenarios"]:
            sid = f"T{s['index']}"
            row = {
                "program": entry["program"],
                "scenario": sid,
                "T": s["testing"],
                "java_sha256": entry["java_sha256"],
                "raw_sha256": entry["raw_sha256"],
            }
            rows.append(row)
            try:
                vars_, config = inputs_for(entry, base, bound)
                symbols = {n: make_symbol(n, v.type) for n, v in vars_.items()}
                engine = ExpressionEngine({n: v.type for n, v in vars_.items()})
                test = engine.evaluate_text(s["testing"], symbols)
                row["typed_bounds"] = {
                    n: [v.type, *effective_bounds(v, config)] for n, v in vars_.items()
                }
                solver = z3.Solver()
                solver.set(timeout=timeout_ms, random_seed=0)
                solver.add(domain_constraint(symbols, vars_, config), test, *engine.guards)
                answer = solver.check()
                row["status"] = str(answer)
                if answer == z3.unsat:
                    rel = Path("empty") / Path(entry["program"]).with_suffix("") / (sid + ".smt2")
                    dest = output / rel
                    dest.parent.mkdir(exist_ok=True, parents=True)
                    dest.write_text(solver.to_smt2(), encoding="utf-8")
                    row["certificate"] = str(rel)
                elif answer == z3.sat:
                    row["model"] = {
                        n: str(solver.model().eval(v, model_completion=True)) for n, v in symbols.items()
                    }
                else:
                    row["reason"] = solver.reason_unknown()
            except (FSFToolError, ValueError, z3.Z3Exception, ArithmeticError) as error:
                row.update(status="unknown", reason=str(error))
    (output / "tasks.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    summary = {
        "tasks": len(rows),
        "states": dict(Counter(r["status"] for r in rows)),
        "unprepared_integral_bound": bound,
        "solver_timeout_ms": timeout_ms,
        "z3": z3.get_version_string(),
        "inventory_sha256": hashlib.sha256(inventory.read_bytes()).hexdigest(),
    }
    (output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary))


def choose(job):
    root, f, statuses, base = job
    work = root / "inputs"
    src = work / f["java"]
    raw = work / f["raw_fsf"]
    for name, key in (
        ("java", "java_sha256"),
        ("raw_fsf", "raw_sha256"),
        ("fsf", "fsf_sha256"),
    ):
        if name in f:
            check(sha(work / f[name]) == f[key], f[name])
    program = parse_java(src)
    unsupported = list(support_issues(program))
    spec = FSFSpec.load(work / f["fsf"]) if "fsf" in f else None
    if not spec:
        unsupported.append(f["error"])
    if not unsupported:
        for issue in validate_fsf(program, spec).issues:
            if issue.severity == "error" and issue.code != "UNSAT_T":
                unsupported.append(issue.message)
    rows = []
    for j, (r, sc) in enumerate(zip(f["scenarios"], read_text_scenarios(raw), strict=True)):
        sid = f"T{sc.index}"
        check((r["testing"], r["defining"]) == (sc.testing, sc.defining), sid)
        family = f["program"]
        audit = statuses[sid]
        check(audit["T"] == sc.testing and audit["raw_sha256"] == f["raw_sha256"], sid)
        types = program.parameters
        tag = f"Task{base + j:04d}"
        d = dict(
            program=family,
            scenario=sid,
            category=f["category"],
            task=tag,
            name=program.class_name,
            method=program.method_name,
            params=types,
            java_sha256=f["java_sha256"],
            raw_sha256=f["raw_sha256"],
            regular_domain=audit["status"],
            diagnostic=unsupported,
        )
        rows.append(d)
        special = (
            len(types) == 1
            and list(types.values()) == ["double"]
            and sc.testing == f"Double.isNaN({next(iter(types))})"
        )
        if audit["status"] == "unsat" and not special:
            d.update(backend="empty")
            continue
        if unsupported:
            safe_program(program)
            aux, scenario = raw_spec(program, raw, sid, 500)
            code, full, ranges, proof = build_spec(aux, scenario, 4096)
            n = math.prod(hi - lo + 1 for lo, hi in ranges.values())
            check(0 < n <= 1002001, (family, sid, n))
            code = code.replace("public class ScenarioSpec implements", f"public class {tag} implements")
            d.update(backend="finite", full=full, ranges=ranges, proof=proof, grid=n)
        else:
            d.update(backend="ieee_nan" if special else "symbolic")
            decl = " ".join(f"{k} {n}=({BOX[k]})__args[{i}];" for i, (n, k) in enumerate(types.items()))
            code = f"public class {tag} implements RunJava.Guard {{ public boolean applies(Object[] __args) {{ {decl} return ({sc.testing}); }} }}\n"
        guard = root / "predicates" / (tag + ".java")
        guard.write_text(code)
        d["predicate_sha256"] = sha(guard)
    return rows


def build(root, workers):
    inventory = root / "inputs/inventory.json"
    check(
        sha(inventory) == read(root / "domains/summary.json")["inventory_sha256"],
        "different inventory",
    )
    status = {}
    for row in lines(root / "domains/tasks.jsonl"):
        status.setdefault(row["program"], {})[row["scenario"]] = row
    check(status, "No FSF scenarios found")
    (root / "predicates").mkdir(exist_ok=False)
    jobs, index = [], 1
    for f in read(inventory):
        jobs.append((root, f, status[f["program"]], index))
        index += len(f["scenarios"])
    with ProcessPoolExecutor(max_workers=workers) as pool:
        rows = [row for group in pool.map(choose, jobs) for row in group]
    check(
        len(set((r["program"], r["scenario"]) for r in rows)) == len(rows) == index - 1,
        "duplicate task",
    )
    dump(root / "plan.json", rows)
    print(len(rows), Counter(r["backend"] for r in rows))

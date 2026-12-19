import argparse
from collections import Counter, defaultdict
import csv
import json
import math
from pathlib import Path
import subprocess
import tempfile

from fsf_tool.corpus.inputs import check, read, lines, sha, inputs_for
from fsf_tool.dataset import read_text_scenarios
from fsf_tool.expression import (
    ExpressionEngine,
    make_symbol,
    domain_constraint,
    effective_bounds,
    model_as_dict,
)
import z3

ROOT = Path(__file__).resolve().parents[1]
MAX_GRID = 1002001


def save_csv(path, records):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)


def java_method(index, types, bounds, group):
    start, names = [], []
    for j, (n, kind) in enumerate(types.items()):
        _, lo, hi = bounds[n]
        if kind == "boolean":
            lo, hi = 0, 1
        init = f"__v{j} != 0" if kind == "boolean" else f"({kind}) __v{j}"
        start.append(f"for (long __v{j}={lo}L; __v{j}<={hi}L; ++__v{j}) {{ {kind} {n}={init};")
        names.append(f"__v{j}")
    code = []
    for j, (t, plan) in enumerate(group):
        term = [
            (
                f"({n}>={lo}L && {n}<={hi}L)"
                if types[n] != "boolean"
                else f"(({n}?1:0)>={lo}L && ({n}?1:0)<={hi}L)"
            )
            for n, (lo, hi) in plan.get("ranges", {}).items()
        ]
        check_grid = "if (!(" + " && ".join(term) + ")) ++__lost;" if term else ""
        code.append(f"""if ({t.testing}) {{ __matches++; __counts[{j}]++; {check_grid} }}""")
    return f"""
    static void test{index}() {{
        long __tested=0, __gap=0, __overlap=0, __lost=0, __undefined=0;
        long[] __counts=new long[{len(group)}];
        String __first="";
        {" ".join(start)}
        int __matches=0;
        __tested++;
        try {{ {" ".join(code)} }}
        catch (ArithmeticException ex) {{ __undefined++; __matches=-1; }}
        if (__matches==0) __gap++;
        if (__matches>1) __overlap++;
        if (__matches!=1 && __first.isEmpty()) __first=java.util.Arrays.toString(new long[]{{{",".join(names)}}});
        {"}" * len(start)}
        System.out.println("{index}|" + __tested+"|"+__gap+"|"+__overlap+"|"+__undefined+"|"+__lost+"|"+java.util.Arrays.toString(__counts)+"|"+__first);
    }}
    """


def java_check(methods):
    text = "public class Partition {\n" + "".join(methods.values())
    text += (
        "public static void main(String[] args) {" + "".join(f"test{i}();" for i in methods) + "}}"
    )
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "Partition.java"
        src.write_text(text, encoding="utf-8")
        subprocess.run(
            [
                "javac",
                "-J-XX:ActiveProcessorCount=1",
                "-proc:none",
                "-encoding",
                "UTF-8",
                "-d",
                tmp,
                src,
            ],
            check=True,
            timeout=60,
        )
        output = subprocess.check_output(
            ["java", "-Xmx256m", "-XX:ActiveProcessorCount=1", "-cp", tmp, "Partition"],
            text=True,
            timeout=90,
        )
    for line in output.splitlines():
        i, n, gap, overlap, undefined, lost, counts, first = line.split("|")
        yield (
            int(i),
            int(n),
            int(gap),
            int(overlap),
            int(undefined),
            int(lost),
            json.loads(counts),
            first,
        )


def relax_arithmetic(formula):
    seen, todo, replacements = set(), [formula], []
    while todo:
        node = todo.pop()
        if node.get_id() in seen:
            continue
        seen.add(node.get_id())
        if z3.is_bv(node) and node.num_args():
            symbol = z3.Const(f"__free_{len(replacements)}", node.sort())
            replacements.append((node, symbol))
        else:
            todo.extend(node.children())
    return z3.substitute(formula, *replacements) if replacements else None


def symbolic(entry, inputs, cfg, group, include_nan, rows):
    types = {k: v.type for k, v in inputs.items()}
    symbols = {n: make_symbol(n, kind) for n, kind in types.items()}
    check(not any(n.startswith("__free_") for n in symbols), "reserved parameter")
    domain = domain_constraint(symbols, inputs, cfg)
    if include_nan:
        check(list(types.values()) == ["double"], "NaN requires a unary double")
        domain = z3.Or(domain, z3.fpIsNaN(next(iter(symbols.values()))))
    conditions, guards = [], []
    for item, plan in group:
        expr = ExpressionEngine(types)
        term = expr.evaluate_text(item.testing, symbols)
        conditions.append(z3.BoolVal(term) if isinstance(term, bool) else term)
        guards.extend(expr.guards)
    for term, row in zip(conditions, rows, strict=True):
        solver = z3.Solver()
        solver.set(timeout=10000, random_seed=0)
        solver.add(domain, term, *guards)
        status = solver.check()
        row["inhabited"] = {z3.sat.r: "yes", z3.unsat.r: "no"}.get(status.r, "unknown")
        if status == z3.sat:
            values = model_as_dict(solver.model(), symbols, inputs)
            for n, val in values.items():
                if isinstance(val, float) and math.isnan(val):
                    values[n] = "NaN"
            row["model"] = json.dumps(values, allow_nan=False)
    checks = dict(
        undefined=z3.Not(z3.And(*guards)) if guards else z3.BoolVal(False),
        gap=z3.Not(z3.Or(*conditions)),
        overlap=z3.Not(z3.AtMost(*conditions, 1)) if len(conditions) > 1 else z3.BoolVal(False),
    )
    proofs = []
    for label, condition in checks.items():
        exact = z3.And(domain, condition)
        relaxed = relax_arithmetic(exact)
        for method, formula in [("relaxed", relaxed), ("exact", exact)]:
            if formula is None:
                continue
            solver = z3.Solver()
            solver.set(timeout=10000, random_seed=0)
            solver.add(formula)
            status = solver.check()
            if method == "relaxed" and status != z3.unsat:
                continue
            proof = dict(
                program=entry["program"],
                check=label,
                method=method,
                status=str(status),
                query=solver.to_smt2(),
            )
            if method == "relaxed":
                original = z3.Solver()
                original.add(exact)
                proof["unrelaxed_query"] = original.to_smt2()
            if status == z3.sat:
                proof["model"] = model_as_dict(solver.model(), symbols, inputs)
            if status == z3.unknown:
                proof["reason"] = solver.reason_unknown()
            proofs.append(proof)
            break
    return proofs


def main(study, out, dataset):
    base = study / "inputs"
    inventory = read(base / "inventory.json")
    require_hash = read(study / "runs/protocol.json")
    check(
        sha(base / "inventory.json") == require_hash["inventory_sha256"]
        and sha(study / "plan.json") == require_hash["plan_sha256"],
        "Study identity",
    )
    plan = {(r["program"], r["scenario"]): r for r in read(study / "plan.json")}
    logged = {(r["program"], r["scenario"]): r for r in lines(study / "domains/tasks.jsonl")}
    check(plan.keys() == logged.keys(), "Domain task list")
    methods, families, scenarios, proofs = {}, [], [], []
    slices = defaultdict(list)
    for i, entry in enumerate(inventory):
        name = entry["program"]
        source = dataset / name
        spec = source.with_suffix(".fsf.txt")
        entry = dict(entry, java=str(source), raw_fsf=str(spec))
        check(
            sha(spec) == entry["raw_sha256"] and sha(base / entry["java"]) == entry["java_sha256"],
            name,
        )
        inputs, cfg = inputs_for(entry, base, 500)
        types = {n: v.type for n, v in inputs.items()}
        bounds = {n: [v.type, *effective_bounds(v, cfg)] for n, v in inputs.items()}
        group = []
        for t in read_text_scenarios(spec):
            key = (name, f"T{t.index}")
            r, domain = plan.pop(key), logged[key]
            check(
                t.testing == domain["T"]
                and bounds == domain["typed_bounds"]
                and r["raw_sha256"] == entry["raw_sha256"]
                and r["params"] == types,
                key,
            )
            group.append((t, r))
            item = dict(
                task=r["task"],
                program=name,
                scenario=key[1],
                backend=r["backend"],
                regular_domain=domain["status"],
                T=t.testing,
                jvm_matches=None,
                inhabited=None,
                model=None,
            )
            scenarios.append(item)
            slices[i].append(item)
        nan = any(r["backend"] == "ieee_nan" for _, r in group)
        width = math.prod(2 if k == "boolean" else hi - lo + 1 for k, lo, hi in bounds.values())
        grid = "double" not in types.values() and width <= MAX_GRID
        family = dict(
            program=name,
            scenarios=len(group),
            typed_bounds=json.dumps(bounds),
            add_nan=nan,
            method="JVM" if grid else "Z3",
            enumerated=None,
            gap=None,
            overlap=None,
            undefined=None,
            finite_grid_losses=None,
            first_counterexample=None,
            partition=None,
        )
        families.append(family)
        if grid:
            methods[i] = java_method(i, types, bounds, group)
            family["enumerated"] = width
        else:
            check(not any(r["backend"] == "finite" for _, r in group), name)
            results = symbolic(entry, inputs, cfg, group, nan, slices[i])
            proofs.extend(results)
            for result in results:
                family[result["check"]] = result["status"]
                if "model" in result:
                    family["first_counterexample"] = json.dumps(result["model"])
            family["partition"] = (
                "yes"
                if all(x["status"] == "unsat" for x in results)
                else "no" if any(x["status"] == "sat" for x in results) else "unknown"
            )
    check(not plan, "Missing input files")
    for i, n, gap, overlap, undefined, lost, counts, first in java_check(methods):
        record = families[i]
        check(n == record["enumerated"], record["program"])
        record.update(
            gap=gap,
            overlap=overlap,
            undefined=undefined,
            finite_grid_losses=lost,
            first_counterexample=first,
            partition="yes" if not (gap or overlap or undefined) else "no",
        )
        for item, total in zip(slices[i], counts, strict=True):
            item["jvm_matches"] = total
            item["inhabited"] = "yes" if total else "no"
            if item["backend"] == "finite":
                pair = lines(study / "runs" / item["task"] / "pairs.jsonl")[0]
                check(
                    pair["original"]["admitted"] == pair["slice"]["admitted"] == total,
                    item["task"],
                )
    check(all(r["partition"] is not None for r in families), "Missing results")
    report = dict(
        programs=len(families),
        scenarios=len(scenarios),
        partition=Counter(r["partition"] for r in families),
        methods=Counter(r["method"] for r in families),
        z3_version=z3.get_version_string(),
        java=subprocess.check_output(["javac", "-version"], text=True).strip(),
        jvm_inputs=sum(x["enumerated"] or 0 for x in families),
        jvm_conditions=sum(x["jvm_matches"] is not None for x in scenarios),
        inhabited=Counter(x["inhabited"] for x in scenarios),
        empty=[x["task"] for x in scenarios if x["inhabited"] == "no"],
        empty_set_matches_main=all(
            (x["inhabited"] == "no") == (x["backend"] == "empty") and x["inhabited"] != "unknown"
            for x in scenarios
        ),
        finite_grid_losses=sum(x["finite_grid_losses"] or 0 for x in families),
        z3_queries=Counter((x["method"] + "_" + x["status"]) for x in proofs),
        scope="Testing conditions only. The input domain is the whole configured box before T. Families with an explicit NaN backend additionally include NaN. No extra precondition or output constraint.",
    )
    out.mkdir(parents=True, exist_ok=False)
    save_csv(out / "programs.csv", families)
    save_csv(out / "conditions.csv", scenarios)
    (out / "queries.jsonl").write_text(
        "".join(json.dumps(x, allow_nan=False) + "\n" for x in proofs)
    )
    (out / "summary.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--study", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--dataset", type=Path, default=ROOT / "FSF-Slicer-Dataset")
    a = p.parse_args()
    main(a.study.resolve(), a.out, a.dataset.resolve())

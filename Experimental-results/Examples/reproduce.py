from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

HERE = Path(__file__).resolve().parent
TOOL = HERE.parents[1] / "Tool"
sys.path.insert(0, str(TOOL))

import yaml
from fsf_tool.expression import ExpressionEngine, expression_variables, parse_expression
from fsf_tool.java_frontend import JavaEmitter, parse_java
from fsf_tool.pipeline import analyze, load_spec
from fsf_tool.serialization import scenario_to_dict
from fsf_tool.slicer import FSFGuidedSlicer
from fsf_tool.tbfv import TBFVEngine
import z3


def require(test, message):
    if not test:
        raise RuntimeError(message)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def csv_file(path, rows):
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def run_analysis(src, spec, folder):
    report = analyze(src, spec, folder)
    require(report["original_compilation"]["ok"], f"{src.name} failed to compile")
    require(
        report["source_sha256"] == digest(src) and report["fsf_sha256"] == digest(spec),
        "Input changed during verification",
    )
    report.pop("report_json", None)
    report.pop("report_html", None)
    report["program"] = os.path.relpath(src, folder)
    report["fsf"] = os.path.relpath(spec, folder)
    for key, s in report["slices"].items():
        require(s["compile_ok"], f"Wrong slice {key}")
        s["output_path"] = os.path.relpath(s["output_path"], folder)
        s["sha256"] = digest(folder / s["output_path"])
        require(
            report["comparison"][key]["behavior"]["status"] == "equivalent",
            f"Equivalence not proved for {key}",
        )
    save(folder / "report.json", report)
    return report


def java(src, driver, *args):
    with tempfile.TemporaryDirectory() as temp:
        subprocess.run(
            ["javac", "-encoding", "UTF-8", "-d", temp, str(src), str(driver)], check=True
        )
        run = subprocess.run(
            ["java", "-cp", temp, driver.stem, *map(str, args)],
            check=True,
            capture_output=True,
            text=True,
        )
        return list(csv.reader(run.stdout.splitlines()))


def prove_unsat(formula, label):
    s = z3.Solver()
    s.set(timeout=10000, random_seed=0)
    s.add(formula)
    require(s.check() == z3.unsat, f"Proof failed for {label}")
    return "unsat"


def motivation():
    x, y, n = z3.Ints("x y n")
    g = x * x
    positive_definition = z3.And(y > 0, y == n * n)
    positive_square = z3.substitute(positive_definition, (y, g), (n, x))
    return {
        "arithmetic": "mathematical integers",
        "example1": {
            "postcondition_admits_zero": z3.is_true(z3.simplify(z3.IntVal(0) >= 0)),
            "f_can_be_zero": prove_unsat(g + 1 == 0, "Example 1"),
        },
        "example2": {
            "g_at_zero": z3.simplify(z3.substitute(g, (x, z3.IntVal(0)))).as_long(),
            "positive_square_can_be_zero": prove_unsat(
                z3.And(positive_definition, y == 0), "Example 2"
            ),
        },
        "example3": {
            "positive_square_rejected_at_x0": z3.is_false(
                z3.simplify(z3.substitute(positive_square, (x, z3.IntVal(0))))
            ),
            "zero_rejected_at_x1": z3.is_false(
                z3.simplify(z3.substitute(g == 0, (x, z3.IntVal(1))))
            ),
            "disjunction_counterexample_with_square_witness_n_equal_x": prove_unsat(
                z3.Not(z3.Or(positive_square, g == 0)), "Example 3"
            ),
        },
    }


def calculator(folder):
    src, spec = HERE / "Calculator.java", HERE / "calculator.fsf.yaml"
    report = run_analysis(src, spec, folder)
    sp = load_spec(src, spec)
    prog = parse_java(src, sp.method)
    slicer = FSFGuidedSlicer(prog, sp)
    pdg = slicer.pdg
    t4 = next(s for s in sp.scenarios if s.id == "T4")
    xt = expression_variables(parse_expression(t4.testing_condition)) & set(sp.inputs)
    xd = expression_variables(parse_expression(t4.defining_condition)) & set(sp.inputs)
    outputs = pdg.export_nodes["return_value"]
    forward = pdg.forward_slice({pdg.parameter_nodes[n] for n in xt | xd})
    backward = pdg.backward_slice(outputs)
    core = forward & backward
    closure = pdg.backward_slice(core | outputs)
    require(
        core == set(report["slices"]["T4"]["core_nodes"]) and closure == backward,
        "Core or closure disagreement",
    )
    t4result = slicer.slice(t4, None)
    kept = slicer._emission_set(frozenset(outputs), backward)
    rendered = JavaEmitter(prog, kept, pdg.node_ids, t4result.pruned_branches).emit()
    listing = folder / "listing2" / "Calculator.java"
    listing.parent.mkdir()
    listing.write_text(rendered, encoding="utf-8")
    compact = "".join(rendered.split())
    require(
        "intresult;result=(num1/num2);returnresult;" in compact and "if(" not in compact,
        "Listing 2 structure differs",
    )
    save(
        folder / "pdg-T4.json",
        {
            "X_T": sorted(xt),
            "X_D": sorted(xd),
            "X": sorted(xt | xd),
            "O": sorted(outputs),
            "core": sorted(core),
            "DepClos_O": sorted(backward),
            "DepClos_core_union_O": sorted(closure),
            "with_seeds_and_declarations_excluding_parameters": sorted(kept),
            "before_temporary_elimination": "listing2/Calculator.java",
            "optimized": report["slices"]["T4"]["output_path"],
        },
    )
    driver = HERE / "CalculatorReplay.java"
    original = java(src, driver, 0)
    observations = []
    for i in range(1, 9):
        k = f"T{i}"
        expected = [r for r in original if r[0] == k]
        sliced = java(folder / report["slices"][k]["output_path"], driver, i)
        require(expected and expected == sliced, f"Calculator disagreement for {k}")
        if i == 4:
            require(java(listing, driver, 4) == expected, "Listing 2 differs")
        for route in ["original_results", "sliced_results"]:
            r = report[route][k]
            require(
                r["soundness"]["status"] == "sound" and r["completeness"]["status"] == "complete",
                f"Calculator verdict {k} {route}",
            )
        for row, s in zip(expected, sliced):
            observations.append(
                dict(
                    scenario=k,
                    num1=row[1],
                    num2=row[2],
                    operator_code=row[3],
                    original=row[4],
                    sliced=s[4],
                )
            )
    csv_file(folder / "jvm.csv", observations)
    return {
        "scenarios": len(report["slices"]),
        "jvm_pairs": len(observations),
        "listing2_pairs": sum(s[0] == "T4" for s in original),
        "T4_closure_equal": True,
    }


def enumerate_paths(src, spec, sid):
    fsf = load_spec(src, spec)
    scenario = next(s for s in fsf.scenarios if s.id == sid)
    engine = TBFVEngine(parse_java(src, fsf.method), fsf)
    expr = ExpressionEngine(engine.types)
    test = expr.evaluate_text(scenario.testing_condition, engine.input_symbols)
    domain = z3.And(engine.domain, test, *expr.guards)
    x = engine.input_symbols["x"]
    solver = z3.Solver()
    solver.set(timeout=fsf.config.solver_timeout_ms, random_seed=fsf.config.random_seed)
    solver.add(domain)
    queries = []
    for i in range(fsf.config.max_paths):
        status = solver.check()
        entry = {"scenario": sid, "query": i + 1, "status": str(status)}
        queries.append(entry)
        if status == z3.unsat:
            return queries
        require(status == z3.sat, "Path enumeration unknown")
        value = solver.model().eval(x, model_completion=True).as_signed_long()
        path = engine.executor.execute({"x": value})
        require(not path.truncated and not path.exception, "Path execution failure")
        n = path.concrete_outputs["return_value"]
        low = sum(j**3 for j in range(1, n)) if n > 0 else -(2**31) - 1
        high = low + n**3 if n > 0 else 0
        interval = z3.And(x > low, x <= high) if n > 0 else x <= 0
        require(low < value <= high and (n > 0 or n == -1), "Path test mismatch")
        entry.update(
            x=value,
            returned=n,
            interval=f"{low} < x <= {high}" if n > 0 else "x <= 0",
            condition_mismatch=prove_unsat(
                z3.And(domain, z3.Xor(interval, path.path_condition)), "path interval"
            ),
            result_mismatch=prove_unsat(
                z3.And(domain, interval, path.outputs["return_value"] != n), "path output"
            ),
        )
        solver.add(z3.Not(path.path_condition))
    raise ValueError("Exhaustion not proved")


def domain_tests(folder):
    records = []
    for row, paths, xmax, nmax, expected in [
        (1, 1, 784, 10, ("partial", "locally_sound", "inconclusive")),
        (2, 128, 783, 10, ("complete", "sound", "complete")),
        (1, 128, 784, 6, ("complete", "unsound", "complete")),
    ]:
        sub = folder / f"row-{row}"
        src = sub / "slices/T_positive/UserInputProgram.java"
        fsf = load_spec(src, sub / "spec.fsf.yaml")
        fsf.config.max_paths = paths
        fsf.inputs["x"].maximum = xmax
        fsf.outputs["return_value"].maximum = nmax
        result = TBFVEngine(parse_java(src, fsf.method), fsf).verify(fsf.scenarios[1])
        require(
            (result.coverage, result.soundness.status, result.completeness.status) == expected,
            "Bounded judgment regression",
        )
        records.append(
            dict(
                base_row=row,
                max_paths=paths,
                max_x=xmax,
                max_n=nmax,
                result=scenario_to_dict(result),
            )
        )
    save(folder.parent / "figure1-regressions.json", records)


def table1(folder):
    src = HERE / "UserInputProgram.java"
    lower = "((return_value - 1) * (return_value - 1) * return_value * return_value) / 4"
    upper = "(return_value * return_value * (return_value + 1) * (return_value + 1)) / 4"
    sample_inputs = [-10, 4, 365, 58, 1, 470, 215, 23]
    base = HERE / "listing3"
    printed = {
        int(x): int(n) for x, n in java(base / "UserInputProgram.java", base / "Replay.java")
    }
    require(sorted(printed) == list(range(-20, 785)), "Incomplete Listing 3 run")
    native, checks, replay, witnesses, timings = [], [], [], [], []
    path_query_count = 0
    for row, (a, b) in enumerate([("<", "<="), ("<=", "<="), ("<", "<"), ("<=", "<")], 1):
        sub = folder / f"row-{row}"
        sub.mkdir(parents=True)
        spec = sub / "spec.fsf.yaml"
        cfg = yaml.safe_load((HERE / "cube_sum.fsf.yaml").read_text())
        cfg["scenarios"][1]["D"] = f"{lower} {a} x && x {b} {upper}"
        spec.write_text(yaml.safe_dump(cfg, sort_keys=False))
        report = run_analysis(src, spec, sub)
        for sid, lo, hi in [("T_nonpositive", -20, 0), ("T_positive", 1, 784)]:
            sliced = sub / report["slices"][sid]["output_path"]
            if row == 1:
                queries = enumerate_paths(sliced, spec, sid)
                require(len(queries) == (2 if hi == 0 else 8), "Unexpected path count")
                path_query_count += len(queries)
                save(sub / f"{sid}-queries.json", queries)
            output = {x: printed[x] for x in range(lo, hi + 1)}
            for mode, code in [("original", src), ("sliced", sliced)]:
                result = report[mode + "_results"][sid]
                raw = java(code, HERE / "CubeOracle.java", row, lo, hi)
                data = [tuple(map(int, item)) for item in raw]
                require(
                    [x for x, _, _ in data] == list(output)
                    and {x: n for x, n, _ in data} == output,
                    "JVM disagreement with Listing 3",
                )
                permitted = {
                    n for n in range(-1, 11) if any(m & (1 << (n + 1)) for _, _, m in data)
                }
                actual = set(output.values())
                bad = [x for x, n, m in data if not m & (1 << (n + 1))]
                missing = permitted - actual
                verdict = ("unsound" if bad else "sound", "incomplete" if missing else "complete")
                require(
                    verdict == (result["soundness"]["status"], result["completeness"]["status"]),
                    "JVM and symbolic judgments differ",
                )
                require(result["coverage"] == "complete", "Solver path coverage incomplete")
                timings.append(
                    dict(
                        row=row,
                        scenario=sid,
                        route=mode,
                        verify_ms=result["elapsed_ms"],
                        paths=len(result["paths"]),
                        generation_checks=result["test_generation_checks"],
                        whole_analysis_ms_once_per_row=report["total_elapsed_ms"],
                    )
                )
                for x, n, mask in data:
                    native.append(
                        dict(
                            row=row,
                            scenario=sid,
                            route=mode,
                            x=x,
                            listing3=printed[x],
                            returned=n,
                            permitted_mask_shift_1=mask,
                        )
                    )
                    if x in bad:
                        witnesses.append(
                            dict(
                                row=row,
                                route=mode,
                                kind="unsound",
                                x=x,
                                output=n,
                                permitted_mask_shift_1=mask,
                            )
                        )
                    for y in sorted(missing):
                        if mask & (1 << (y + 1)):
                            witnesses.append(
                                dict(
                                    row=row,
                                    route=mode,
                                    kind="incomplete",
                                    x=x,
                                    output=y,
                                    permitted_mask_shift_1=mask,
                                )
                            )
                for i, x in enumerate(sample_inputs, 1):
                    if x in output:
                        require(output[x] == printed[x], "Sample replay disagreement")
                        replay.append(
                            dict(
                                row=row,
                                route=mode,
                                sample_order=i,
                                x=x,
                                listing3=printed[x],
                                observed=output[x],
                            )
                        )
                if hi:
                    checks.append(
                        dict(
                            row=row,
                            route=mode,
                            soundness=verdict[0],
                            completeness=verdict[1],
                            permitted=sorted(permitted),
                            reached=sorted(actual),
                            unsound_inputs=bad,
                            missing=sorted(missing),
                        )
                    )
    for name, rows in [
        ("verdicts", checks),
        ("jvm", native),
        ("sample-inputs", replay),
        ("witnesses", witnesses),
        ("timings", timings),
    ]:
        csv_file(folder / (name + ".csv"), rows)
    examples = []
    for x in [6, 120]:
        n = printed[x]
        xs = [j for j in range(1, 785) if printed[j] == n]
        require(xs == list(range(min(xs), max(xs) + 1)), "Disjoint input regions")
        examples.append(dict(x=x, n=n, lower_exclusive=min(xs) - 1, upper_inclusive=max(xs)))
    require(
        [(r["n"], r["lower_exclusive"], r["upper_inclusive"]) for r in examples]
        == [(2, 1, 9), (5, 100, 225)],
        "Example 6 differs",
    )
    save(folder / "example6.json", examples)
    domain_tests(folder)
    return {
        "judgments_by_variant": [r for r in checks if r["route"] == "sliced"],
        "adapter_and_slice_jvm_calls": len(native),
        "listing3_jvm_calls": len(printed),
        "sample_replay_rows": len(replay),
        "row1_explicit_path_queries": path_query_count,
        "scope": "JVM -20..0 sampled and 1..784 exhaustive. Symbolic int minimum..784. Output -1..10.",
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, default=Path("example-run"))
    out = p.parse_args().out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        p.error("Use an empty or new output directory.")
    summary = {
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "input_sha256": {
            str(p.relative_to(TOOL.parent)): digest(p)
            for p in sorted(
                [
                    *(TOOL / "fsf_tool").glob("*.py"),
                    *HERE.rglob("*.java"),
                    *HERE.glob("*.yaml"),
                    Path(__file__).resolve(),
                ]
            )
        },
    }
    summary["examples_1_to_3"] = motivation()
    summary["example_4"] = calculator(out / "calculator")
    summary["table1"] = table1(out / "table1")
    save(out / "summary.json", summary)
    print("Example checks complete.")
    print(out / "summary.json")


if __name__ == "__main__":
    main()

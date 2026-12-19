from __future__ import annotations

import hashlib
import itertools
import json
import math
import re
import struct
import subprocess
from functools import cached_property
from time import perf_counter_ns as now

import z3

from fsf_tool.errors import FSFToolError
from fsf_tool.expression import (
    ExpressionEngine,
    domain_constraint,
    expression_variables,
    make_symbol,
    model_as_dict,
    output_constraint,
    parse_expression,
)
from fsf_tool.models import Judgment
from fsf_tool.serialization import scenario_to_dict
from fsf_tool.tbfv import TBFVEngine

from .inputs import FSFSpec, check, inputs_for, parse_java


def wire(value, kind):
    if kind == "double":
        return "7ff8000000000000" if math.isnan(value) else struct.pack(">d", value).hex()
    return str(value).lower()


def key_for(data, specs):
    return tuple(wire(data[name], v.type) for name, v in specs.items())


def extra_inputs(spec, predicate, independent_limit):
    from fsf_tool.expression import effective_bounds

    selected = {}
    domains = []
    thresholds = [int(x) for x in re.findall(r"(?<![.\w])(-?\d{1,10})(?![.\w])", predicate)]
    for name, v in spec.inputs.items():
        low, high = effective_bounds(v, spec.config)
        if v.type == "boolean":
            candidates = [False, True]
        else:
            candidates = (
                [-0.0, 0.0, -1.0, 1.0, -5e-324, 5e-324, -2.5, 3.25]
                if v.type == "double"
                else [0, -1, 1, 2, -2, 3]
            )
            if low is not None and high is not None:
                candidates += [low, high, low + 1, high - 1, (low + high) // 2]
            for n in thresholds:
                candidates.extend((n, n - 1, n + 1))
            if v.type == "char":
                candidates.extend(map(ord, "+-*/%a"))
        unique = {}
        for value in candidates:
            if low is not None and not low <= value <= high:
                continue
            value = float(value) if v.type == "double" else value
            unique.setdefault(wire(value, v.type), value)
        domains.append(list(unique.values()))
    engine = ExpressionEngine({name: v.type for name, v in spec.inputs.items()})
    varying = [
        (tuple(values[(i + j) % len(values)] for j, values in enumerate(domains)))
        for i in range(max(map(len, domains), default=0))
    ]
    vectors = itertools.chain(varying, itertools.islice(itertools.product(*domains), 2400))
    for values in vectors:
        if len(selected) >= independent_limit:
            break
        data = dict(zip(spec.inputs, values))
        key = key_for(data, spec.inputs)
        if key in selected:
            continue
        try:
            if engine.evaluate_text(predicate, data) is not True:
                continue
        except (FSFToolError, ArithmeticError, ValueError, TypeError):
            continue
        selected[key] = data
    return selected.values()


def symbolic(executor, data, return_type, ex):
    subs = []
    for name, symbol in executor.input_symbols.items():
        value = data[name]
        if z3.is_fp(symbol):
            concrete = z3.fpBVToFP(z3.BitVecVal(int(wire(value, "double"), 16), 64), z3.Float64())
        elif z3.is_bool(symbol):
            concrete = z3.BoolVal(value)
        else:
            concrete = z3.BitVecVal(value, symbol.size())
        subs.append((symbol, concrete))

    def at_input(term):
        return z3.simplify(z3.substitute(term, *subs)) if isinstance(term, z3.AstRef) else term

    path = z3.simplify(ex.path_condition)
    applies = z3.is_true(at_input(path))
    if ex.truncated or (ex.exception or "").startswith("unsupported:"):
        return {
            "condition_holds": applies,
            "available": False,
            "reason": "loop_bound" if ex.truncated else ex.exception,
        }
    if ex.exception:
        outcome = {"kind": "exception", "value": ex.exception}
    elif return_type == "void":
        outcome = {"kind": "return", "value": "null"}
    else:
        value = at_input(ex.outputs["return_value"])
        if isinstance(value, z3.AstRef):
            if z3.is_bv_value(value):
                value = value.as_long() if return_type == "char" else value.as_signed_long()
            elif z3.is_fp_value(value):
                bits = (
                    "7ff8000000000000"
                    if value.isNaN()
                    else format(z3.simplify(z3.fpToIEEEBV(value)).as_long(), "016x")
                )
                value = bits
            elif z3.is_true(value) or z3.is_false(value):
                value = z3.is_true(value)
            else:
                return {
                    "available": False,
                    "condition_holds": applies,
                    "reason": "nonground output",
                }
        if return_type == "double" and not isinstance(value, str):
            value = wire(value, "double")
        outcome = {"kind": "return", "value": str(value).lower()}
    return {
        "condition_holds": applies,
        "available": True,
        "outcome": outcome,
    }


class NaNEngine(TBFVEngine):
    @cached_property
    def domain(self):
        check(len(self.input_symbols) == 1, "Unexpected NaN input")
        return z3.fpIsNaN(next(iter(self.input_symbols.values())))

    def _completeness(self, scenario, defining_ast, testing, paths, full, names, sound=False):
        if sound and full and len(names) == 1:
            name = next(iter(names))
            y = self.spec.outputs[name]
            if (
                y.type == "double"
                and y.source == "return"
                and y.minimum is None
                and y.maximum is None
                and scenario.defining_condition == f"Double.isNaN({name})"
                and any(not p.truncated and not p.exception and name in p.outputs for p in paths)
            ):
                return Judgment(
                    "complete",
                    "Covered and sound. A returned canonical NaN witnesses the only specified output.",
                )
        return super()._completeness(scenario, defining_ast, testing, paths, full, names, sound)


def predicate(entry, data, spec):
    engine = ExpressionEngine({k: v.type for k, v in spec.inputs.items()})
    term = engine.evaluate_text(entry.testing_condition, data)
    return z3.And(term, *engine.guards)


def domain_only(f, folder, sid, program):
    variables, config = inputs_for(f, folder, 500)
    inputs = {k: make_symbol(k, v.type) for k, v in variables.items()}
    engine = ExpressionEngine({k: v.type for k, v in variables.items()})
    t = next(s["testing"] for s in f["scenarios"] if f"T{s['index']}" == sid)
    check(
        program.parameters == {k: v.type for k, v in variables.items()},
        "Incompatible signature",
    )
    start = now()
    test = engine.evaluate_text(t, inputs)
    solver = z3.Solver()
    solver.set(random_seed=0, timeout=10000)
    solver.add(domain_constraint(inputs, variables, config), test, *engine.guards)
    query = solver.to_smt2()
    begin = now()
    status = solver.check()
    end = now()
    check(status == z3.unsat, (sid, "Could not reproduce empty-domain proof", status))
    return dict(
        soundness="inconclusive",
        completeness="inconclusive",
        admitted=0,
        smt_solving_ms=(end - begin) / 1e6,
        path_derivation_ms=(begin - start) / 1e6,
        dynamic_execution_ms=0.0,
        jvm_inside_ms=0.0,
        jvm_wall_ms=0.0,
    ), dict(empty_proof=query)


def run_jvm(classes, binary, row, data, clocks):
    kinds = row["params"]
    cmd = [
        "java",
        "-Xmx512m",
        "-XX:ActiveProcessorCount=1",
        "-Duser.language=en",
        "-Duser.country=US",
        "-cp",
        str(classes),
        "RunJava",
        binary,
        row["method"],
        ",".join(kinds.values()),
        row["task"],
    ]
    if row["backend"] == "finite":
        for n in kinds:
            cmd.extend(map(str, row["ranges"][n]))
    payload = "".join(
        ",".join(wire(point[n], kind) for n, kind in kinds.items()) + "\n" for point in data
    )
    start = now()
    p = subprocess.run(cmd, text=True, input=payload, capture_output=True, timeout=60)
    wall = (now() - start) / 1e6
    check(p.returncode == 0, (p.stderr[:500], row["task"], binary))
    replies = [line.split("\t") for line in p.stdout.splitlines()]
    k, ns = replies.pop()
    j, dyn, setup = replies.pop()
    check(
        k == "inside_ns" and j == "profile_ns" and 0 <= int(dyn) <= int(ns) - int(setup),
        row["task"],
    )
    clocks["jvm_execution_ms"] = int(dyn) / 1e6
    clocks["jvm_transform_ms"] = int(setup) / 1e6
    return replies, wall, int(ns) / 1e6


def finite(rows, wall, inside, plan):
    (result,) = rows
    count, admitted, bad, missing, allowed, reached = map(int, result[:-1])
    check(count == plan["grid"] and admitted > 0, "empty or wrong finite box")
    return dict(
        soundness="sound" if bad < 0 else "unsound",
        completeness="complete" if missing == 0 else "incomplete",
        admitted=admitted,
        dynamic_execution_ms=inside,
        jvm_wall_ms=wall,
        jvm_inside_ms=inside,
        smt_solving_ms=0.0,
        path_derivation_ms=0.0,
        trace_sha256=result[-1],
    ), dict(
        first_failure=bad,
        missing=missing,
        required=allowed,
        reached=reached,
        checked_grid=count,
        proof=plan["proof"],
    )


def decision_boundaries(test):
    term = test.arg(0) if z3.is_not(test) else test
    if term.num_args() != 2 or not z3.is_bv(term.arg(0)):
        return
    if term.decl().kind() not in (
        z3.Z3_OP_SLEQ,
        z3.Z3_OP_SLT,
        z3.Z3_OP_SGEQ,
        z3.Z3_OP_SGT,
        z3.Z3_OP_EQ,
        z3.Z3_OP_DISTINCT,
    ):
        return
    a, b = term.children()
    delta = z3.SignExt(1, a) - z3.SignExt(1, b)
    for offset in (0, -1, 1):
        yield delta == offset


def at_input(point, symbols):
    eqs = []
    for n, symbol in symbols.items():
        v = point[n]
        if z3.is_fp(symbol):
            raw = z3.BitVecVal(int(wire(v, "double"), 16), 64)
            eqs.append(symbol == z3.fpBVToFP(raw, z3.Float64()))
        else:
            eqs.append(symbol == v)
    return z3.And(*eqs) if eqs else z3.BoolVal(True)


def certify(engine, scenario, result, budget, clocks):
    def execute(data):
        before = now()
        execution = engine.executor.execute(data)
        clocks["extra_concrete_ms"] += (now() - before - execution.symbolic_ns) / 1e6
        clocks["extra_symbolic_ms"] += execution.symbolic_ns / 1e6
        return execution

    spec = engine.spec
    tests = {}
    details = []
    proofs = []
    seen = set()
    solver_ns = 0
    base = z3.And(engine.domain, predicate(scenario, engine.input_symbols, spec))

    def add(point):
        key = tuple(wire(point[k], v.type) for k, v in spec.inputs.items())
        if key not in tests:
            tests[key] = point

    for path in result.paths:
        add(path.test_case)
    seed_count = len(tests)
    if budget == 0:
        for test in tests.values():
            details.append(symbolic(engine.executor, test, engine.program.return_type, execute(test)))
        return list(tests.values()), details, [], 0.0, seed_count

    def probe(formula, path_id, kind):
        nonlocal solver_ns
        raw = formula.sexpr()
        digest = hashlib.sha256(raw.encode()).hexdigest()
        if digest in seen or len(proofs) >= budget:
            return
        seen.add(digest)
        builder = z3.Solver()
        builder.add(formula)
        before = now()
        smt2 = builder.to_smt2()
        clocks["query_transport_ms"] += (now() - before) / 1e6
        s = z3.Solver()
        s.set(
            random_seed=spec.config.random_seed,
            timeout=spec.config.solver_timeout_ms,
            rlimit=30000,
        )
        before = now()
        s.from_string(smt2)
        clocks["query_transport_ms"] += (now() - before) / 1e6
        t = now()
        status = s.check()
        solver_ns += now() - t
        record = dict(index=path_id, kind=kind, query_sha256=digest, status=str(status), smt2=smt2)
        if status == z3.sat:
            model = model_as_dict(s.model(), engine.input_symbols, spec.inputs)
            record["test"] = model
            if len(tests) < spec.config.max_paths:
                add(model)
        if status == z3.unknown:
            record["reason"] = s.reason_unknown()
        proofs.append(record)

    if result.paths:
        union = z3.Or(*(p.path_condition for p in result.paths))
        probe(base, 0, "admission")
        probe(z3.And(base, z3.Not(union)), 0, "uncovered")
        try:
            ast = parse_expression(scenario.defining_condition)
            names = sorted(expression_variables(ast) & set(spec.outputs))
            a = ExpressionEngine(engine.types)
            symbols = {n: engine.output_symbols[n] for n in names}
            d = a.evaluate(ast, {**engine.input_symbols, **symbols})
            allowed = z3.And(d, output_constraint(symbols, spec.outputs), *a.guards)
            if names and all(set(names) <= set(p.outputs) for p in result.paths):
                state = z3.Or(
                    *(
                        z3.And(
                            p.path_condition,
                            *(symbols[n] == p.outputs[n] for n in names),
                        )
                        for p in result.paths
                    )
                )
                probe(z3.And(base, state, z3.Not(allowed)), 0, "violates_D")
                probe(z3.And(base, allowed, z3.Not(state)), 0, "other_allowed_pair")
                params = list(engine.input_symbols.values())
                reached = z3.Exists(params, z3.And(base, state)) if params else z3.And(base, state)
                probe(z3.And(base, allowed, z3.Not(reached)), 0, "missing_output")
        except (FSFToolError, TypeError, ValueError, z3.Z3Exception) as error:
            proofs.append(
                dict(
                    index=0,
                    kind="image_crosscheck",
                    status="unsupported",
                    reason=str(error),
                )
            )
    for path in result.paths:
        if len(proofs) >= budget:
            break
        ex = execute(path.test_case)
        probe(z3.And(base, path.path_condition), path.index, "reach")
        probe(
            z3.And(
                base,
                path.path_condition,
                z3.Not(at_input(path.test_case, engine.input_symbols)),
            ),
            path.index,
            "other_input",
        )
        prefix = base
        for condition in ex.path_conditions:
            if len(proofs) >= budget:
                break
            probe(z3.And(prefix, z3.Not(condition)), path.index, "alternative")
            for cut in decision_boundaries(condition):
                probe(z3.And(prefix, cut), path.index, "boundary")
            prefix = z3.And(prefix, condition)
    if not isinstance(engine, NaNEngine) and len(tests) < spec.config.max_paths:
        for point in extra_inputs(
            spec, scenario.testing_condition, min(8, spec.config.max_paths - len(tests))
        ):
            add(point)
    for test in tests.values():
        details.append(symbolic(engine.executor, test, engine.program.return_type, execute(test)))
    return list(tests.values()), details, proofs, solver_ns / 1e6, seed_count


def symbolic_route(classes, binary, plan, program, spec, scenario, budget, clocks):
    core_start = now()
    engine = (NaNEngine if plan["backend"] == "ieee_nan" else TBFVEngine)(program, spec)
    result = engine.verify(scenario)
    clocks["tbfv_engine_ms"] = (now() - core_start) / 1e6
    phases = result.phase_ms
    before = now()
    tests, details, proofs, solver, seeds = certify(engine, scenario, result, budget, clocks)
    derivation = (now() - before) / 1e6 - solver
    rows, wall, inside = run_jvm(classes, binary, plan, tests, clocks)
    check(len(rows) == len(tests), "Unexpected observation count")
    conflicts = 0
    for test, detail, (kind, value, trace) in zip(tests, details, rows, strict=True):
        detail.update(
            input=test,
            trace_level="lines",
            java_trace=trace,
            actual=dict(kind=kind, value=value),
        )
        if detail["available"] and (
            not detail["condition_holds"] or detail["outcome"] != detail["actual"]
        ):
            conflicts += 1
    sound = result.soundness.status
    complete = result.completeness.status
    invalid_certificate = any(
        (p["kind"] == "uncovered" and p["status"] == "sat")
        or (p["kind"] in ("admission", "reach") and p["status"] == "unsat")
        or (p["kind"] == "violates_D" and p["status"] == "sat" and sound == "sound")
        or (p["kind"] == "missing_output" and p["status"] == "sat" and complete == "complete")
        for p in proofs
    )
    if conflicts or not rows or invalid_certificate:
        sound = complete = "inconclusive"
    row = dict(
        soundness=sound,
        completeness=complete,
        paths=len(result.paths),
        replayed=len(rows),
        seed_witnesses=seeds,
        additional_trace="lines" if len(tests) > seeds else "none",
        jvm_conflicts=conflicts,
        comparable=sum(d["available"] for d in details),
        smt_solving_ms=phases.get("smt_solving", 0.0) + solver,
        path_derivation_ms=phases.get("path_derivation", 0.0) + derivation,
        dynamic_execution_ms=phases.get("dynamic_execution", 0.0) + inside,
        jvm_inside_ms=inside,
        jvm_wall_ms=wall,
        prefix_checks=len(proofs),
        invalid_certificate=invalid_certificate,
        prefix_unsupported=sum(p["status"] == "unsupported" for p in proofs),
        prefix_unknown=sum(p["status"] == "unknown" for p in proofs),
        prefix_solver_ms=solver,
        replay_derivation_ms=derivation,
    )
    return row, dict(verifier=scenario_to_dict(result), witnesses=details, prefixes=proofs)


def route(classes, binary, row, src, f, base, budget, clocks):
    start = now()
    clocks.update(
        extra_concrete_ms=0.0,
        extra_symbolic_ms=0.0,
        query_transport_ms=0.0,
        jvm_execution_ms=0.0,
        jvm_transform_ms=0.0,
    )
    program = parse_java(src, row["method"])
    sid = row["scenario"]
    if row["backend"] == "empty":
        stats, detail = domain_only(f, base, sid, program)
    elif row["backend"] == "finite":
        stats, detail = finite(*run_jvm(classes, binary, row, [], clocks), row)
    else:
        spec = FSFSpec.load(base / f["fsf"])
        sc = next(s for s in spec.scenarios if s.id == sid)
        stats, detail = symbolic_route(classes, binary, row, program, spec, sc, budget, clocks)
    stats.update(clocks)
    stats["gross_dynamic_ms"] = stats["dynamic_execution_ms"]
    stats["gross_path_ms"] = stats["path_derivation_ms"]
    stats["dynamic_execution_ms"] += (
        clocks["extra_concrete_ms"] + clocks["jvm_execution_ms"] - stats["jvm_inside_ms"]
    )
    stats["path_derivation_ms"] -= clocks["extra_concrete_ms"] + clocks["query_transport_ms"]
    before = now()
    evidence = json.dumps(detail, ensure_ascii=False, default=str)
    stats["evidence_json_ms"] = (now() - before) / 1e6
    encoded = '{"stats":' + json.dumps(stats, allow_nan=False) + ',"evidence":' + evidence + "}"
    end = now()
    stats["verify_start_ns"] = start
    stats["verify_end_ns"] = end
    stats["verify_ms"] = (end - start) / 1e6
    return stats, encoded

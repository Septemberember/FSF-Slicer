from itertools import product
from time import perf_counter_ns

import z3

from .errors import FSFToolError
from .expression import (
    ExpressionEngine,
    effective_bounds,
    output_constraint,
    model_as_dict,
    parse_expression,
    z3_text,
)
from .models import Judgment, PathRecord, ScenarioResult


def conjuncts(term):
    return term.children() if z3.is_and(term) else [term]


def float_comparison(term):
    atom = term.arg(0) if z3.is_not(term) else term
    return atom.num_args() == 2 and z3.is_fp(atom.arg(0))


def integral_threshold(term):
    atom = term.arg(0) if z3.is_not(term) else term
    if atom.decl().kind() not in (z3.Z3_OP_FPA_LT, z3.Z3_OP_FPA_LE):
        return term
    x, bound = atom.children()
    if z3.is_fp_value(x):
        x, bound = bound, x
    if not z3.is_fp_value(bound) or bound.isNaN() or x.sort() != z3.Float64():
        return term
    if x.decl().kind() in (z3.Z3_OP_FPA_MUL, z3.Z3_OP_FPA_DIV):
        mode, base, scale = x.children()
        if (
            not mode.eq(z3.RNE())
            or not z3.is_fp_value(scale)
            or scale.isNaN()
            or scale.isInf()
            or scale.isZero()
            or scale.isNegative()
        ):
            return term
        x = base
    if (
        not z3.is_app_of(x, z3.Z3_OP_FPA_TO_FP)
        or x.num_args() != 2
        or not x.arg(0).eq(z3.RNE())
        or not z3.is_bv(x.arg(1))
        or x.arg(1).size() != 32
    ):
        return term
    bv = x.arg(1)

    def at(i):
        test = z3.simplify(z3.substitute(term, (bv, z3.BitVecVal(i, 32))))
        if z3.is_true(test) or z3.is_false(test):
            return z3.is_true(test)
        raise ValueError("Expected a constant IEEE comparison.")

    lo, hi = -(1 << 31), (1 << 31) - 1
    initial = at(lo)
    if initial == at(hi):
        return z3.BoolVal(initial)
    while hi > lo + 1:
        middle = (lo + hi) // 2
        if at(middle) == initial:
            lo = middle
        else:
            hi = middle
    return bv <= lo if initial else bv > lo


def implied_path(assumptions, path):
    facts = set(assumptions)
    for atom in assumptions:
        if z3.is_app_of(atom, z3.Z3_OP_FPA_LE):
            facts.add(z3.Not(z3.fpLT(atom.arg(1), atom.arg(0))))
        elif z3.is_app_of(atom, z3.Z3_OP_FPA_LT):
            facts.add(z3.Not(z3.fpLEQ(atom.arg(1), atom.arg(0))))
            facts.add(z3.Not(z3.fpLT(atom.arg(1), atom.arg(0))))
        elif z3.is_not(atom) and z3.is_app_of(atom.arg(0), z3.Z3_OP_SLEQ):
            a, b = atom.arg(0).children()
            facts.add(b <= a)
            facts.add(z3.simplify(a != b))
        elif z3.is_eq(atom) and z3.is_bv(atom.arg(0)):
            a, b = atom.children()
            facts.add(a <= b)
            facts.add(b <= a)
            if not z3.is_bv_value(a) and not z3.is_bv_value(b):
                facts.add(z3.BitVecVal(0, a.size()) <= z3.simplify(a - b))
                facts.add(z3.BitVecVal(0, a.size()) <= z3.simplify(b - a))
    return [term for term in conjuncts(path) if not z3.is_true(term) and term not in facts]


def normalize_divisions(formula):
    replacements = []
    stack, seen = [formula], set()
    while stack:
        node = stack.pop()
        if node.get_id() in seen:
            continue
        seen.add(node.get_id())
        if z3.is_app_of(node, z3.Z3_OP_FPA_DIV) and node.arg(2).eq(z3.FPVal(1, node.sort())):
            replacements.append((node, node.arg(1)))
        elif z3.is_app_of(node, z3.Z3_OP_FPA_DIV) and node.arg(1).eq(node.arg(2)):
            cast = node.arg(1)
            if (
                z3.is_app_of(cast, z3.Z3_OP_FPA_TO_FP)
                and cast.num_args() == 2
                and z3.is_bv(cast.arg(1))
                and cast.arg(1).size() == 32
                and cast.sort() == z3.Float64()
            ):
                replacements.append(
                    (node, z3.If(cast.arg(1) == 0, z3.fpNaN(cast.sort()), z3.FPVal(1, cast.sort())))
                )
        stack.extend(node.children())
    return z3.simplify(z3.substitute(formula, *replacements)) if replacements else formula


def probe_points(symbols, bounds, assumptions):
    hints = {n: [0, 1, -1, lo, hi] for n, (lo, hi) in bounds.items()}
    seen = set()
    stack = list(assumptions)
    while stack:
        node = stack.pop()
        if node.get_id() in seen:
            continue
        seen.add(node.get_id())
        if z3.is_app_of(node, z3.Z3_OP_BADD) and node.num_args() == 2:
            left, right = node.children()
            if z3.is_bv_value(left) and z3.is_const(right) and str(right) in hints:
                zero = -left.as_signed_long()
                hints[str(right)].extend((zero, zero + 1, zero - 1))
        stack.extend(node.children())
    candidates = []
    for name in symbols:
        lo, hi = bounds[name]
        candidates.append(list(dict.fromkeys(n for n in hints[name] if lo <= n <= hi)))
    for values in product(*candidates):
        yield dict(zip(symbols, values))


def witness(verifier, scenario, testing, terms, relaxed, generation):
    symbols = verifier.input_symbols
    bounds = {n: effective_bounds(v, verifier.spec.config) for n, v in verifier.spec.inputs.items()}
    solver = verifier._solver()
    solver.set(rlimit=12000)
    solver.add(verifier.domain, *relaxed)
    seed = None
    generation.append(1)
    if verifier._check(solver) == z3.sat:
        seed = model_as_dict(solver.model(), symbols, verifier.spec.inputs)
    engine = ExpressionEngine(verifier.types)
    predicate = parse_expression(scenario.testing_condition)

    def valid(point):
        if engine.evaluate(predicate, point) is not True:
            return False
        bindings = [(symbol, z3.BitVecVal(point[n], symbol.size())) for n, symbol in symbols.items()]
        return z3.is_true(z3.simplify(z3.substitute(testing, *bindings)))

    if seed is not None and valid(seed):
        return seed
    if len(symbols) == 1 and len(relaxed) < len(terms):
        cuts = [integral_threshold(t) for t in terms if float_comparison(t)]
        if cuts and all(not float_comparison(c) for c in cuts):
            solver.add(*cuts)
            generation.append(1)
            if verifier._check(solver) == z3.sat:
                point = model_as_dict(solver.model(), symbols, verifier.spec.inputs)
                if valid(point):
                    return point
    for index, point in enumerate(probe_points(symbols, bounds, terms)):
        if index >= 128:
            return None
        if valid(point):
            return point
        if seed and len(symbols) == 2:
            for name in symbols:
                adjusted = dict(seed, **{name: point[name]})
                if valid(adjusted):
                    return adjusted
    return None


def verify_guard_path(verifier, scenario, testing, defined, names, guards, started):
    if (
        guards
        or verifier.program.return_type != "double"
        or names != {"return_value"}
        or len(verifier.spec.inputs) not in (1, 2, 3)
        or any(v.type != "int" for v in verifier.spec.inputs.values())
        or verifier.spec.outputs["return_value"].type != "double"
        or not z3.is_bool(testing)
    ):
        return None
    try:
        terms = conjuncts(z3.simplify(testing))
        relaxed = [term for term in terms if not float_comparison(term)]
        generation = []
        paths = []
        dynamic = 0
        exclusions = []
        for _ in range(min(4, verifier.spec.config.max_paths)):
            pending = z3.And(testing, *exclusions) if exclusions else testing
            point = witness(verifier, scenario, pending, terms, relaxed + exclusions, generation)
            if point is None:
                return None
            begin = perf_counter_ns()
            execution = verifier.executor.execute(point)
            dynamic += perf_counter_ns() - begin - execution.symbolic_ns
            if execution.exception or execution.truncated or "return_value" not in execution.outputs:
                return None
            condition = z3.simplify(execution.path_condition)
            if paths and any(condition.eq(p.path_condition) for p in paths):
                return None
            actual = {"return_value": execution.outputs["return_value"]}
            engine = ExpressionEngine(verifier.types)
            correct = engine.evaluate(defined, {**verifier.input_symbols, **actual})
            bounds = output_constraint(actual, verifier.spec.outputs)
            valid = z3.simplify(z3.And(correct, bounds, *engine.guards))
            if not z3.is_true(valid):
                reduced = normalize_divisions(valid)
                if not z3.is_true(reduced):
                    solver = verifier._solver()
                    solver.set(rlimit=16000)
                    solver.add(
                        verifier.domain, normalize_divisions(z3.simplify(testing)), z3.Not(reduced)
                    )
                    if verifier._check(solver) != z3.unsat:
                        return None
            paths.append(
                PathRecord(
                    len(paths) + 1,
                    point,
                    condition,
                    z3_text(condition),
                    dict(execution.outputs),
                    {k: z3_text(v) for k, v in execution.outputs.items()},
                    execution.trace,
                    execution.loop_iterations,
                )
            )
            missing = implied_path(terms, condition)
            if not missing:
                break
            exclusions.append(z3.Not(z3.And(*(integral_threshold(t) for t in missing))))
            solver = verifier._solver()
            solver.set(rlimit=40000)
            solver.add(verifier.domain, *relaxed, *exclusions)
            check = verifier._check(solver)
            if check == z3.unsat:
                break
            if check != z3.sat:
                return None
        else:
            return None
        image = ExpressionEngine(verifier.types).evaluate(
            defined, {**verifier.input_symbols, **verifier.output_symbols}
        )
        symbol = verifier.output_symbols["return_value"]
        if not z3.is_bool(image) or not (
            verifier._functional_outputs(image, {symbol})
            or verifier._functional_outputs(z3.simplify(image), {symbol})
        ):
            return None
        elapsed = perf_counter_ns() - started
        return ScenarioResult(
            scenario.id,
            Judgment(
                "sound",
                "The witnessed paths cover T. All observations satisfy D and the declared bounds.",
            ),
            Judgment(
                "complete",
                "Each allowed observation is fixed by its input and is realized by the covered paths.",
            ),
            "complete",
            paths,
            ["GUARD_IMPLICATION: verified using necessary conjuncts of T and checked inputs."],
            elapsed / 1e6,
            len(generation),
            {
                "dynamic_execution": dynamic / 1e6,
                "path_derivation": (elapsed - dynamic - verifier.solver_ns) / 1e6,
                "smt_solving": verifier.solver_ns / 1e6,
            },
        )
    except (ArithmeticError, ValueError, FSFToolError, z3.Z3Exception):
        return None

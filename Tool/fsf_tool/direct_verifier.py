from time import perf_counter_ns

from javalang import tree
import z3

from .errors import FSFToolError
from .expression import (
    BOOLEAN_TYPES,
    INTEGER_TYPES,
    ExpressionEngine,
    effective_bounds,
    expression_variables,
    parse_expression,
    z3_text,
)
from .models import Judgment, PathRecord, ScenarioResult, TYPE_LIMITS
from .java_parser import walk_nodes


def _fixed_integral_output(verifier, defined, names):
    if (
        len(names) != 1
        or not isinstance(defined, tree.BinaryOperation)
        or defined.operator != "=="
        or getattr(defined, "prefix_operators", None)
    ):
        return False
    name = next(iter(names))
    kind = verifier.spec.outputs[name].type
    for ref, expr in ((defined.operandl, defined.operandr), (defined.operandr, defined.operandl)):
        if (
            isinstance(ref, tree.MemberReference)
            and ref.member == name
            and not ref.qualifier
            and not ref.prefix_operators
            and not ref.postfix_operators
            and not ref.selectors
            and not names.intersection(expression_variables(expr))
        ):
            typ = ExpressionEngine(verifier.types).kind(expr)
            return (typ in INTEGER_TYPES and kind in INTEGER_TYPES) or (
                typ in BOOLEAN_TYPES and kind in BOOLEAN_TYPES
            )
    return False


def _constant_image(verifier, defined, names, path):
    if len(names) != 1:
        return None
    name = next(iter(names))
    spec = verifier.spec.outputs[name]
    if (path.exception and spec.source != "exception") or name not in path.outputs:
        return None
    if isinstance(defined, tree.MemberReference):
        if (
            defined.member != name
            or defined.qualifier
            or defined.postfix_operators
            or defined.selectors
            or spec.type not in BOOLEAN_TYPES
            or any(op != "!" for op in defined.prefix_operators or [])
        ):
            return None
        expected = len(defined.prefix_operators or []) % 2 == 0
    elif (
        isinstance(defined, tree.BinaryOperation)
        and defined.operator == "=="
        and not getattr(defined, "prefix_operators", None)
    ):
        lhs, rhs = defined.operandl, defined.operandr
        if isinstance(lhs, tree.Literal):
            lhs, rhs = rhs, lhs
        if (
            not isinstance(lhs, tree.MemberReference)
            or lhs.member != name
            or lhs.qualifier
            or lhs.prefix_operators
            or lhs.postfix_operators
            or lhs.selectors
            or not isinstance(rhs, tree.Literal)
            or rhs.selectors
            or rhs.postfix_operators
        ):
            return None
        expected = ExpressionEngine({}).evaluate(rhs, {})
    else:
        return None
    value = path.outputs[name]
    if isinstance(value, z3.AstRef):
        value = z3.simplify(value)
        if z3.is_true(value) or z3.is_false(value):
            value = z3.is_true(value)
        elif z3.is_bv_value(value):
            value = value.as_long() if spec.type == "char" else value.as_signed_long()
        else:
            return None
    if spec.type in ("bool", "boolean") and type(value) is bool and type(expected) is bool:
        in_domain = True
    elif spec.type in TYPE_LIMITS and type(value) is int and type(expected) is int:
        low, high = TYPE_LIMITS[spec.type]
        in_domain = (
            (low if spec.minimum is None else spec.minimum)
            <= expected
            <= (high if spec.maximum is None else spec.maximum)
        )
    else:
        return None
    if in_domain and expected == value:
        return (
            Judgment("sound", "The only covered output is the specified constant."),
            Judgment("complete", "The nonempty scenario produces the specified singleton image."),
        )
    sound = Judgment(
        "unsound", "The witnessed output fails the constant specification or its bounds.", path.test_case
    )
    if not in_domain:
        return sound, Judgment(
            "complete",
            "The specified constant lies outside the declared output domain, so the required image is empty.",
        )
    return sound, Judgment(
        "incomplete",
        "The specified constant is missing from the complete program image.",
        {name: expected},
    )


def _literal_bounds(node, types, hints):
    if not isinstance(node, tree.BinaryOperation) or getattr(node, "prefix_operators", None):
        return
    if node.operator == "&&":
        _literal_bounds(node.operandl, types, hints)
        _literal_bounds(node.operandr, types, hints)
        return
    lhs, rhs, op = node.operandl, node.operandr, node.operator
    if isinstance(lhs, tree.Literal) and isinstance(rhs, tree.MemberReference):
        lhs, rhs = rhs, lhs
        op = {"<": ">", ">": "<", "<=": ">=", ">=": "<="}.get(op, op)
    if not (
        isinstance(lhs, tree.MemberReference)
        and lhs.member in types
        and not lhs.qualifier
        and isinstance(rhs, tree.Literal)
        and op in ("==", "!=", "<", ">", "<=", ">=")
    ):
        return
    value = ExpressionEngine(types).evaluate(rhs, {})
    if type(value) is bool:
        if op in ("==", "!="):
            hints[lhs.member] = value if op == "==" else not value
    elif type(value) in (int, float):
        hints[lhs.member] = value + {"<": -1, ">": 1, "!=": 1}.get(op, 0)


def _concrete_witnesses(verifier, scenario, *, try_constants=False):
    spec = verifier.spec
    bounds = {n: effective_bounds(v, spec.config) for n, v in spec.inputs.items()}
    predicate = parse_expression(scenario.testing_condition)
    hints = {}
    _literal_bounds(predicate, verifier.types, hints)
    evaluator = ExpressionEngine(verifier.types)
    seen = set()
    for attempt in range(5):
        values = {}
        for name, (lo, hi) in bounds.items():
            hint = hints.get(name) if attempt < 3 else None
            if lo is not None and lo > hi:
                return
            if lo is None:
                values[name] = hint if type(hint) is bool else (attempt in (1, 4))
            else:
                seed = hint if type(hint) in (int, float) else (0, 1, -1, lo, hi)[attempt]
                value = min(hi, max(lo, seed))
                values[name] = float(value) if spec.inputs[name].type == "double" else int(value)
        key = tuple(values.values())
        if key in seen:
            continue
        seen.add(key)
        try:
            if evaluator.evaluate(predicate, values) is not True:
                continue
        except (FSFToolError, ArithmeticError):
            continue
        yield values
    if try_constants:
        if len(bounds) == 2 and all(lo is not None for lo, _ in bounds.values()):
            offsets = []
            for sub in walk_nodes(predicate):
                if isinstance(sub, tree.Literal):
                    v = evaluator.evaluate(sub, {})
                    if type(v) is int and abs(v) > 1:
                        offsets.extend((v, v + 1, v - 1))
            for offset in dict.fromkeys(offsets):
                for name in bounds:
                    trial = {
                        n: min(h, max(l, offset if n == name else 0)) for n, (l, h) in bounds.items()
                    }
                    key = tuple(trial.values())
                    if key not in seen:
                        seen.add(key)
                        try:
                            if evaluator.evaluate(predicate, trial) is True:
                                yield trial
                        except (FSFToolError, ArithmeticError):
                            continue
        if len(bounds) in (2, 3) and all(lo is not None for lo, _ in bounds.values()):
            for base, variant in ((1, 2), (2, 1), (1, 0), (2, 0), (-1, 2)):
                for name in bounds:
                    trial = {
                        key: min(hi, max(lo, variant if key == name else base))
                        for key, (lo, hi) in bounds.items()
                    }
                    key = tuple(trial.values())
                    if key in seen:
                        continue
                    seen.add(key)
                    try:
                        if evaluator.evaluate(predicate, trial) is True:
                            yield trial
                    except (FSFToolError, ArithmeticError):
                        continue
        for literal in (node for node in walk_nodes(predicate) if isinstance(node, tree.Literal)):
            value = evaluator.evaluate(literal, {})
            if type(value) is not int:
                continue
            for name, (lo, hi) in bounds.items():
                if lo is None or not lo <= value <= hi:
                    continue
                candidate = {**values, name: value}
                key = tuple(candidate.values())
                if key in seen:
                    continue
                seen.add(key)
                try:
                    if evaluator.evaluate(predicate, candidate) is True:
                        yield candidate
                except (FSFToolError, ArithmeticError):
                    continue


def _witness(verifier, scenario, testing):
    for values in _concrete_witnesses(verifier, scenario):
        if type(testing) is bool:
            if testing:
                return values
            continue
        bindings = []
        for name, symbol in verifier.input_symbols.items():
            value = values[name]
            concrete = (
                z3.BoolVal(value)
                if z3.is_bool(symbol)
                else z3.FPVal(value, symbol.sort())
                if z3.is_fp(symbol)
                else z3.BitVecVal(value, symbol.size())
            )
            bindings.append((symbol, concrete))
        if z3.is_true(z3.simplify(z3.substitute(testing, *bindings))):
            return values
    return None


def _total_integer_predicate(node):
    if getattr(node, "selectors", None) or getattr(node, "postfix_operators", None):
        return False
    if any(op not in {"!", "+", "-", "~"} for op in getattr(node, "prefix_operators", ()) or ()):
        return False
    if isinstance(node, tree.MemberReference):
        return not node.qualifier
    if isinstance(node, tree.Literal):
        return ExpressionEngine({}).kind(node) in INTEGER_TYPES | BOOLEAN_TYPES
    if isinstance(node, tree.MethodInvocation):
        return (
            node.qualifier == "Math"
            and node.member == "abs"
            and len(node.arguments) == 1
            and _total_integer_predicate(node.arguments[0])
        )
    if isinstance(node, tree.TernaryExpression):
        return all(_total_integer_predicate(v) for v in (node.condition, node.if_true, node.if_false))
    if isinstance(node, tree.BinaryOperation) and node.operator in {"%", "/"}:
        divisor = node.operandr
        return (
            isinstance(divisor, tree.Literal)
            and _total_integer_predicate(divisor)
            and type(ExpressionEngine({}).evaluate(divisor, {})) is int
            and ExpressionEngine({}).evaluate(divisor, {}) != 0
            and _total_integer_predicate(node.operandl)
        )
    return (
        isinstance(node, tree.BinaryOperation)
        and node.operator
        in {
            "&&",
            "||",
            "==",
            "!=",
            "<",
            "<=",
            ">",
            ">=",
            "+",
            "-",
            "*",
            "&",
            "|",
            "^",
            "<<",
            ">>",
            ">>>",
        }
        and _total_integer_predicate(node.operandl)
        and _total_integer_predicate(node.operandr)
    )


def total_condition(predicate, types):
    if _total_integer_predicate(predicate):
        return True
    from .decision_tree import GuardSpace, OutsideFragment, ALL

    try:
        _, domain = GuardSpace(types).boolean(predicate)
        return domain == ALL
    except OutsideFragment:
        return False


def verify_literal_return(verifier, scenario, started):
    body = verifier.program.method.body
    if (
        len(body) != 1
        or not isinstance(body[0], tree.ReturnStatement)
        or not isinstance(body[0].expression, tree.Literal)
    ):
        return None
    if not all(v.type in INTEGER_TYPES | BOOLEAN_TYPES for v in verifier.spec.inputs.values()):
        return None
    if any(
        (var.source or ("return" if name == "return_value" else name)) not in ("return", "exception")
        for name, var in verifier.spec.outputs.items()
    ):
        return None
    try:
        defined = parse_expression(scenario.defining_condition)
        if not isinstance(defined, tree.BinaryOperation) or defined.operator != "==":
            return None
        names = expression_variables(defined) & verifier.spec.outputs.keys()
        if not (
            isinstance(defined.operandl, tree.Literal) or isinstance(defined.operandr, tree.Literal)
        ):
            return None
        predicate = parse_expression(scenario.testing_condition)
        if (
            not total_condition(predicate, verifier.types)
            or ExpressionEngine(verifier.types).kind(predicate) not in BOOLEAN_TYPES
        ):
            return None
        witness = next(_concrete_witnesses(verifier, scenario, try_constants=True), None)
        if witness is None:
            return None
        run_started = perf_counter_ns()
        from .executor import ConcolicExecutor

        execution = ConcolicExecutor(verifier.program, verifier.spec, witness).execute(witness)
        derivation_started = perf_counter_ns()
        if execution.exception or execution.truncated or not names.issubset(execution.outputs):
            return None
        path = PathRecord(
            1,
            witness,
            z3.BoolVal(True),
            "True",
            execution.outputs,
            {n: z3_text(v) for n, v in execution.outputs.items()},
            execution.trace,
            0,
            False,
            None,
        )
        judgments = _constant_image(verifier, defined, names, path)
        if judgments is None:
            return None
    except (FSFToolError, ValueError, ArithmeticError, z3.Z3Exception):
        return None
    finished = perf_counter_ns()
    return ScenarioResult(
        scenario.id,
        *judgments,
        "complete",
        [path],
        [],
        (finished - started) / 1e6,
        0,
        {
            "dynamic_execution": (derivation_started - run_started - execution.symbolic_ns) / 1e6,
            "path_derivation": (finished - derivation_started + execution.symbolic_ns) / 1e6,
            "smt_solving": 0.0,
        },
    )


def verify_direct_return(verifier, scenario, testing, defined, names, guards, started):
    body = verifier.program.method.body
    if len(body) != 1 or not isinstance(body[0], tree.ReturnStatement) or guards:
        return None
    try:
        witness = _witness(verifier, scenario, testing)
    except (FSFToolError, ValueError, ArithmeticError, z3.Z3Exception):
        return None
    if witness is None:
        return None
    run_started = perf_counter_ns()
    execution = verifier.executor.execute(witness)
    derive_started = perf_counter_ns()
    if execution.truncated or (execution.exception or "").startswith("unsupported:"):
        return None
    condition = z3.simplify(execution.path_condition)
    if not z3.is_true(condition):
        if not z3.is_false(z3.simplify(z3.And(testing, z3.Not(condition)))):
            return None
    if not execution.exception and not names.issubset(execution.outputs):
        return None
    if execution.exception and not any(verifier.spec.outputs[n].source == "exception" for n in names):
        return None
    path = PathRecord(
        1,
        witness,
        condition,
        z3_text(condition),
        dict(execution.outputs),
        {n: z3_text(v) for n, v in execution.outputs.items()},
        list(execution.trace),
        execution.loop_iterations,
        False,
        execution.exception,
    )
    derived = perf_counter_ns() - derive_started + execution.symbolic_ns
    try:
        pair = _constant_image(verifier, defined, names, path)
    except (FSFToolError, ArithmeticError, z3.Z3Exception):
        pair = None
    if pair is None:
        sound = verifier._soundness(scenario, defined, testing, [path], True, names)
        if sound.status == "sound" and _fixed_integral_output(verifier, defined, names):
            complete = Judgment(
                "complete",
                "Each admissible input fixes a unique integral or Boolean output, and full-domain soundness realizes it.",
            )
        else:
            complete = verifier._completeness(
                scenario, defined, testing, [path], True, names, sound.status == "sound"
            )
    else:
        sound, complete = pair
    return ScenarioResult(
        scenario.id,
        sound,
        complete,
        "complete",
        [path],
        [],
        (perf_counter_ns() - started) / 1e6,
        0,
        {
            "dynamic_execution": (derive_started - run_started - execution.symbolic_ns) / 1e6,
            "path_derivation": derived / 1e6,
            "smt_solving": verifier.solver_ns / 1e6,
        },
    )

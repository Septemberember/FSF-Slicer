from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from itertools import islice, product
from pathlib import Path

import javalang.tree as jt
import z3
from javalang.ast import Node

from fsf_tool.dataset import read_text_scenarios
from fsf_tool.errors import FSFToolError
from fsf_tool.expression import (
    ExpressionEngine,
    domain_constraint,
    effective_bounds,
    make_symbol,
    parse_expression,
)
from fsf_tool.interval_pruning import (
    INVERSE,
    REVERSE,
    IntervalDispatch,
    integer_literal,
    plain_name,
)
from fsf_tool.java_frontend import JavaEmitter, parse_java
from fsf_tool.models import FSFSpec, FunctionalScenario
from fsf_tool.slicer import FSFGuidedSlicer
from fsf_tool.support import support_issues

from .inputs import checked
from .linear_predicate import specialize_return

INT = (-(2**31), 2**31 - 1)


def _walk(root):
    pending = [root]
    while pending:
        item = pending.pop()
        if isinstance(item, Node):
            yield item
            pending.extend(item.children)
            if "selectors" not in item.attrs:
                pending.extend(getattr(item, "selectors", None) or [])
        elif isinstance(item, (tuple, list)):
            pending.extend(item)


def _clean(node):
    return not any(
        getattr(node, field, None)
        for field in ("selectors", "prefix_operators", "postfix_operators")
    )


def _interval(node, env):
    if isinstance(node, jt.Literal):
        value = integer_literal(node)
        if value is not None and INT[0] <= value <= INT[1] and not node.value.lower().endswith("l"):
            return value, value
    if not _clean(node):
        return None
    if isinstance(node, jt.MemberReference):
        return env.get(plain_name(node))
    if not isinstance(node, jt.BinaryOperation):
        return None
    left, right = _interval(node.operandl, env), _interval(node.operandr, env)
    if left is None or right is None:
        return None
    (a, b), (c, d) = left, right
    if node.operator == "+":
        lo, hi = a + c, b + d
    elif node.operator == "-":
        lo, hi = a - d, b - c
    elif node.operator == "*":
        values = (a * c, a * d, b * c, b * d)
        lo, hi = min(values), max(values)
    elif node.operator == "/" and c == d and c > 0:
        lo, hi = (n // c if n >= 0 else -((-n) // c) for n in (a, b))
    else:
        return None
    return (lo, hi) if INT[0] <= lo <= hi <= INT[1] else INT


def _decide(node, env):
    if not isinstance(node, jt.BinaryOperation) or not _clean(node):
        return None
    op = node.operator
    if op in ("&&", "||"):
        left = _decide(node.operandl, env)
        if left is None or left == (op == "||"):
            return left
        return _decide(node.operandr, env)
    if op not in REVERSE:
        return None
    left, right = _interval(node.operandl, env), _interval(node.operandr, env)
    if left is None or right is None:
        return None
    (a, b), (c, d) = left, right
    if op in (">", ">="):
        a, b, c, d, op = c, d, a, b, REVERSE[op]
    if op == "<":
        return True if b < c else False if a >= d else None
    if op == "<=":
        return True if b <= c else False if a > d else None
    if b < c or d < a:
        return op == "!="
    if a == b == c == d:
        return op == "=="
    return None


def _restrict(node, env, positive=True):
    if (
        not isinstance(node, jt.BinaryOperation)
        or getattr(node, "postfix_operators", None)
        or getattr(node, "selectors", None)
    ):
        return env
    if any(op != "!" for op in getattr(node, "prefix_operators", None) or []):
        return env
    if len(getattr(node, "prefix_operators", None) or []) % 2:
        positive = not positive
    op = node.operator
    if op in ("&&", "||"):
        left = _restrict(node.operandl, env, positive)
        if positive == (op == "&&"):
            return _restrict(node.operandr, left, positive)
        right = _restrict(node.operandr, env, positive)
        return {k: (min(v[0], right[k][0]), max(v[1], right[k][1])) for k, v in left.items()}
    if op not in REVERSE:
        return env
    for a, b, rel in (
        (node.operandl, node.operandr, op),
        (node.operandr, node.operandl, REVERSE[op]),
    ):
        name, value = plain_name(a), _interval(b, {})
        if name in env and value and value[0] == value[1]:
            pair = IntervalDispatch.restrict(env[name], rel if positive else INVERSE[rel], value[0])
            return dict(env, **{name: pair})
    return env


def _forget_writes(node, env):
    for sub in _walk(node):
        if isinstance(sub, jt.Assignment):
            env.pop(plain_name(sub.expressionl), None)
        elif isinstance(sub, jt.MemberReference) and (
            sub.postfix_operators or any(x in ("++", "--") for x in sub.prefix_operators or [])
        ):
            env.pop(sub.member, None)


def _advance(stmt, env):
    if (
        isinstance(stmt, jt.LocalVariableDeclaration)
        and stmt.type.name == "int"
        and not stmt.type.dimensions
        and len(stmt.declarators) == 1
    ):
        var = stmt.declarators[0]
        pair = None if var.dimensions else _interval(var.initializer, env)
        if pair is not None:
            env[var.name] = pair
            return
    if isinstance(stmt, jt.StatementExpression) and isinstance(stmt.expression, jt.Assignment):
        assignment = stmt.expression
        name = plain_name(assignment.expressionl)
        if name in env and assignment.type == "=":
            pair = _interval(assignment.value, env)
            if pair is not None:
                env[name] = pair
                return
    _forget_writes(stmt, env)


def _loop_skip(stmt, env):
    if isinstance(stmt, jt.WhileStatement):
        return _decide(stmt.condition, env) is False
    ctrl = stmt.control
    if not isinstance(ctrl, jt.ForControl):
        return False
    if ctrl.init:
        init = ctrl.init
        if (
            not isinstance(init, jt.VariableDeclaration)
            or init.type.name != "int"
            or init.type.dimensions
            or len(init.declarators) != 1
            or init.declarators[0].dimensions
        ):
            return False
        var = init.declarators[0]
        pair = _interval(var.initializer, env)
        if pair is None:
            return False
        env = dict(env, **{var.name: pair})
    return _decide(ctrl.condition, env) is False


def _specialize(program, testing, bounds):
    params = program.parameters
    src = program.source
    if (
        any(kind != "int" for kind in params.values())
        or "\\u" in src
        or any(arg.varargs for arg in program.method.parameters)
    ):
        return src, [], "outside integer profile"
    env = {}
    for name in params:
        pair = bounds.get(name, INT)
        if (
            not isinstance(pair, (list, tuple))
            or len(pair) != 2
            or not all(type(n) is int for n in pair)
            or not INT[0] <= pair[0] <= pair[1] <= INT[1]
        ):
            raise ValueError(f"Invalid int bounds for {name}")
        env[name] = tuple(pair)
    try:
        test = parse_expression(testing)
        if any(
            isinstance(n, jt.Assignment)
            or any(
                x in ("++", "--")
                for x in (getattr(n, "prefix_operators", None) or [])
                + (getattr(n, "postfix_operators", None) or [])
            )
            for n in _walk(test)
        ):
            return src, [], "side effects in T"
        env = _restrict(test, env)
    except FSFToolError:
        return src, [], "unsupported T"
    if any(lo > hi for lo, hi in env.values()):
        return src, [], "empty input box"
    offsets = [0]
    for line in src.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(line))

    def offset(pos):
        return offsets[pos.line - 1] + pos.column - 1

    spans, pending = {}, []
    for token in program.tokens:
        if token.value == "{":
            pending.append(token.position)
        elif token.value == "}":
            start = pending.pop()
            spans[start] = (offset(start), offset(token.position) + 1)
    edits, proof = [], []
    for stmt in program.method.body or []:
        if getattr(stmt, "label", None):
            _forget_writes(stmt, env)
            continue
        if (
            isinstance(stmt, jt.IfStatement)
            and isinstance(stmt.then_statement, jt.BlockStatement)
            and (stmt.else_statement is None or isinstance(stmt.else_statement, jt.BlockStatement))
        ):
            selected = _decide(stmt.condition, env)
            if selected is not None:
                used = stmt.then_statement if selected else stmt.else_statement
                end = spans[(stmt.else_statement or stmt.then_statement).position][1]
                replacement = src[slice(*spans[used.position])] if used is not None else ""
                proof.append(
                    dict(line=stmt.position.line, kind="if", selected=selected, ranges=dict(env))
                )
                terminal = (
                    used
                    and used.statements
                    and isinstance(used.statements[-1], (jt.ReturnStatement, jt.ThrowStatement))
                )
                if terminal:
                    end = JavaEmitter(program)._body_offsets()[1]
                    replacement += "\n    "
                edits.append((offset(stmt.position), end, replacement))
                if terminal:
                    break
                if used is not None:
                    inner = dict(env)
                    for sub in used.statements or []:
                        _advance(sub, inner)
                    env = {k: inner[k] for k in env if k in inner}
                continue
        if (
            isinstance(stmt, (jt.ForStatement, jt.WhileStatement))
            and isinstance(stmt.body, jt.BlockStatement)
            and _loop_skip(stmt, env)
        ):
            proof.append(
                dict(line=stmt.position.line, kind="loop-entry", selected=False, ranges=dict(env))
            )
            edits.append((offset(stmt.position), spans[stmt.body.position][1], ""))
            continue
        _advance(stmt, env)
    for start, end, replacement in reversed(edits):
        src = src[:start] + replacement + src[end:]
    return src, proof, "" if edits else "no removable top-level guard proved"


@dataclass(frozen=True)
class PhysicalSlice:
    source: str
    mode: str
    proofs: list
    reason: str

    @property
    def family(self):
        if self.mode == "pdg":
            return "primary"
        if self.mode in {"source_guard", "linear_predicate"}:
            return self.mode
        return "identity"


def prepare(entry, inventory_dir, scenario_id):
    folder = Path(inventory_dir)
    java = checked(folder / entry["java"], entry["java_sha256"])
    raw = checked(folder / entry["raw_fsf"], entry["raw_sha256"])
    family = read_text_scenarios(raw)
    if [asdict(row) for row in family] != entry["scenarios"]:
        raise ValueError(f"Inventory disagrees with original FSF {raw}")
    chosen = next(row for row in family if f"T{row.index}" == scenario_id)
    spec = (
        FSFSpec.load(checked(folder / entry["fsf"], entry["fsf_sha256"]))
        if "fsf" in entry
        else None
    )
    program = parse_java(java, spec.method if spec else None)
    if spec is None:
        methods = [
            m for m in program.class_decl.methods if m.name != "main"
        ] or program.class_decl.methods
        if len(methods) != 1:
            raise ValueError(f"Specify the target method for {java}")
        program.method = methods[0]
        return program, None, FunctionalScenario(scenario_id, chosen.testing, chosen.defining)
    scenario = next(s for s in spec.scenarios if s.id == scenario_id)
    if scenario.testing_condition != chosen.testing:
        raise ValueError(f"Prepared FSF disagrees with original T in {raw}")
    return program, spec, scenario


def _linear(statements):
    for statement in statements or []:
        if isinstance(statement, jt.BlockStatement):
            if not _linear(statement.statements):
                return False
        elif not isinstance(
            statement,
            (
                jt.ReturnStatement,
                jt.ThrowStatement,
                jt.LocalVariableDeclaration,
                jt.StatementExpression,
            ),
        ):
            return False
    return True


def _concrete_witness(node, spec, narrowed):
    kinds = {n: v.type for n, v in spec.inputs.items()}
    engine = ExpressionEngine(kinds, choose=bool)
    constants = [integer_literal(n) for n in _walk(node) if isinstance(n, jt.Literal)]
    near = [y for x in constants if type(x) is int for y in (x, x - 1, x + 1)]
    values = []
    for n, v in spec.inputs.items():
        if v.type in {"boolean", "bool"}:
            values.append([False, True])
        else:
            low, high = narrowed.get(n, effective_bounds(v, spec.config))
            seeds = [0, 1, -1, low, high, (low + high) // 2] + near + [2, -2]
            values.append(list(dict.fromkeys(max(low, min(high, x)) for x in seeds)))
    if not values:
        candidates = [()]
    else:
        common = [
            tuple(pool[i % len(pool)] for pool in values) for i in range(max(map(len, values)))
        ]
        neutral = [pool[0] for pool in values]
        axis = [
            tuple(neutral[:i] + [x] + neutral[i + 1 :])
            for i, pool in enumerate(values)
            for x in pool[1:]
        ]
        grid = product(*(pool[:4] for pool in values))
        candidates = dict.fromkeys(common + axis + list(islice(grid, 40)))
    for valueset in islice(candidates, 64):
        try:
            if engine.evaluate(node, dict(zip(kinds, valueset))) is True:
                return True
        except (ArithmeticError, ValueError):
            continue
        except (FSFToolError, z3.Z3Exception):
            return False
    return False


def _domain_state(program, spec, scenario, bounds):
    if spec is None:
        return "raw"
    if program.parameters != {n: v.type for n, v in spec.inputs.items()}:
        return "unknown"
    node = parse_expression(scenario.testing_condition)
    narrowed = {}
    if all(t == "int" for t in program.parameters.values()):
        narrowed = _restrict(node, bounds)
        if any(lo > hi for lo, hi in narrowed.values()):
            return "empty"
        decided = _decide(node, narrowed)
        if decided is not None:
            return "nonempty" if decided else "empty"
    if _concrete_witness(node, spec, narrowed):
        return "nonempty"
    types = program.parameters
    symbols = {n: make_symbol(n, k) for n, k in types.items()}
    engine = ExpressionEngine(types)
    testing = engine.evaluate(node, symbols)
    obligation = z3.And(
        domain_constraint(symbols, spec.inputs, spec.config), *engine.guards, testing
    )
    context = z3.Context()
    solver = z3.SimpleSolver(ctx=context)
    solver.set(rlimit=12000, random_seed=0)
    solver.add(obligation.translate(context))
    answer = solver.check()
    return "nonempty" if answer == z3.sat else "empty" if answer == z3.unsat else "unknown"


def _construct(program, spec, scenario, clocks):
    original = program.source
    if _linear(program.method.body):
        simplified = specialize_return(program, scenario.testing_condition)
        if simplified is not None:
            source, proof = simplified
            return PhysicalSlice(source, "linear_predicate", [proof], "")
        return PhysicalSlice(
            original,
            "linear_original",
            [],
            "all statements are straight-line; preserve expression evaluation",
        )
    bounds = (
        {key: effective_bounds(v, spec.config) for key, v in spec.inputs.items() if v.type == "int"}
        if spec is not None
        else {}
    )
    try:
        domain = _domain_state(program, spec, scenario, bounds)
    except (FSFToolError, z3.Z3Exception) as exc:
        domain = f"unmodelled T ({exc})"
    if domain == "empty":
        return PhysicalSlice(original, "empty_original", [], "T has an empty domain")
    issues = support_issues(program)
    has_short_return = any(
        isinstance(stmt, jt.ReturnStatement)
        and any(
            isinstance(n, jt.BinaryOperation) and n.operator in ("&&", "||")
            for n in _walk(stmt.expression)
        )
        for stmt in _walk(program.method)
    )
    if domain == "nonempty" and not issues and not has_short_return:
        try:
            result = FSFGuidedSlicer(program, spec, preserve_structure=True, clocks=clocks).slice(
                scenario
            )
            if result.source != original:
                return PhysicalSlice(
                    result.source, "pdg", result.pruning_proofs, " ".join(result.warnings)
                )
            reason = " ".join(result.warnings) or "primary retained the complete method"
        except (FSFToolError, z3.Z3Exception, NotImplementedError) as exc:
            reason = f"primary declined: {type(exc).__name__}: {exc}"
    else:
        reason = "; ".join(issues) or (
            "preserve short-circuit return" if has_short_return else f"T domain: {domain}"
        )
    sliced, proofs, detail = _specialize(program, scenario.testing_condition, bounds)
    if proofs:
        return PhysicalSlice(sliced, "source_guard", proofs, reason)
    return PhysicalSlice(
        original, "conservative_original", [], "; ".join(filter(None, (reason, detail)))
    )


def construct(program, spec, scenario, *, output_path=None, clocks=None):
    result = _construct(program, spec, scenario, clocks)
    if (
        result.mode == "empty_original"
        and spec is not None
        and spec.inputs
        and all(v.type == "int" for v in spec.inputs.values())
    ):
        full = replace(
            spec,
            inputs={
                name: replace(v, minimum=-(1 << 31), maximum=(1 << 31) - 1)
                for name, v in spec.inputs.items()
            },
        )
        candidate = _construct(program, full, scenario, clocks)
        if candidate.mode != "empty_original":
            result = replace(candidate, reason="Java int domain after bounded exclusion. " + candidate.reason)
    if output_path is not None:
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(result.source.encode("utf-8"))
    return result

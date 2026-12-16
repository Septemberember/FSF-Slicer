from itertools import product
from math import prod
from time import perf_counter_ns
import re

from javalang import tree
import z3

from .errors import FSFToolError
from .expression import ExpressionEngine, parse_expression, z3_text
from .immutable_loop import necessary_conjuncts
from .interval_pruning import IntervalDispatch
from .java_frontend import expression_source
from .models import Judgment, PathRecord, ScenarioResult


class Outside(ValueError):
    pass


def require(ok):
    if not ok:
        raise Outside()


def i32(v):
    return ((v + (1 << 31)) & 0xFFFFFFFF) - (1 << 31)


def div(a, b):
    return i32((-1 if (a < 0) != (b < 0) else 1) * (abs(a) // abs(b)))


def highest(v):
    x = v & 0xFFFFFFFF
    return i32(1 << (x.bit_length() - 1)) if x else 0


def plain(n):
    return not any(getattr(n, k, None) for k in ("selectors", "prefix_operators", "postfix_operators"))


class Compile:
    def __init__(self, params):
        self.vars = {n: (f"v{i}", "int") for i, n in enumerate(params)}
        self.depth = 0
        self.saw_bits = False

    def binary(self, op, a, b):
        x, k = a
        y, right_type = b
        if op in ("&&", "||"):
            require(k == right_type == "boolean")
            return f"({x} {'and' if op == '&&' else 'or'} {y})", "boolean"
        require(k == right_type)
        if op in ("==", "!=") or k == "int" and op in ("<", "<=", ">", ">="):
            return f"({x} {op} {y})", "boolean"
        require(k == "int")
        if op in (">>>", "<<", ">>", "&", "^", "|"):
            self.saw_bits = True
        if op in ("+", "-", "*", "&", "^", "|"):
            return f"i32({x} {op} {y})", "int"
        if op == "/":
            return f"div({x},{y})", "int"
        if op == "%":
            return f"rem({x},{y})", "int"
        if op in (">>>", ">>", "<<"):
            left = f"({x} & 4294967295)" if op == ">>>" else x
            operator = ">>" if op == ">>>" else op
            return f"i32({left} {operator} ({y} & 31))", "int"
        raise Outside()

    def expr(self, n):
        require(
            n is not None
            and not getattr(n, "selectors", None)
            and not getattr(n, "postfix_operators", None)
        )
        if isinstance(n, tree.MemberReference):
            require(not n.qualifier and n.member in self.vars)
            v, k = self.vars[n.member]
        elif isinstance(n, tree.Literal):
            if n.value in ("true", "false"):
                v, k = n.value.title(), "boolean"
            else:
                require(re.fullmatch(r"0|[1-9][0-9]{0,9}", n.value) and int(n.value) < 2**31)
                v, k = n.value, "int"
        elif isinstance(n, tree.BinaryOperation):
            v, k = self.binary(n.operator, self.expr(n.operandl), self.expr(n.operandr))
        elif isinstance(n, tree.TernaryExpression):
            pred, kind = self.expr(n.condition)
            left, k = self.expr(n.if_true)
            right, other = self.expr(n.if_false)
            require(kind == "boolean" and k == other)
            v = f"({left} if {pred} else {right})"
        elif isinstance(n, tree.MethodInvocation):
            args = [self.expr(arg) for arg in n.arguments]
            require(all(k == "int" for _, k in args))
            if (
                n.qualifier in ("Integer", "java.lang.Integer")
                and n.member in ("bitCount", "highestOneBit")
                and len(args) == 1
            ):
                self.saw_bits = True
                v = f"{'popcount' if n.member == 'bitCount' else 'highest'}({args[0][0]})"
            elif (
                n.qualifier in ("Math", "java.lang.Math")
                and n.member in ("max", "min")
                and len(args) == 2
            ):
                v = f"{n.member}({args[0][0]},{args[1][0]})"
            else:
                raise Outside()
            k = "int"
        else:
            raise Outside()
        for op in reversed(getattr(n, "prefix_operators", None) or []):
            if op == "!" and k == "boolean":
                v = f"(not {v})"
            elif op in ("+", "-", "~") and k == "int":
                v = f"i32({op}{v})"
            else:
                raise Outside()
        return v, k

    def write(self, n):
        if isinstance(n, tree.MemberReference):
            ops = (n.prefix_operators or []) + (n.postfix_operators or [])
            require(
                not n.qualifier and not n.selectors and n.member in self.vars and ops in (["++"], ["--"])
            )
            v, k = self.vars[n.member]
            require(k == "int")
            return f"{v}=i32({v}{'+1' if ops == ['++'] else '-1'})"
        require(
            isinstance(n, tree.Assignment)
            and isinstance(n.expressionl, tree.MemberReference)
            and plain(n.expressionl)
            and not n.expressionl.qualifier
            and n.expressionl.member in self.vars
        )
        dest = self.vars[n.expressionl.member]
        val = self.expr(n.value)
        if n.type != "=":
            val = self.binary(n.type[:-1], dest, val)
        require(val[1] == dest[1])
        return f"{dest[0]}={val[0]}"

    def stmts(self, nodes, level):
        lines = []

        def add(text):
            lines.append("    " * level + text)

        for n in nodes:
            require(not getattr(n, "label", None))
            if isinstance(n, tree.VariableDeclaration):
                k = n.type.name
                require(k in ("int", "boolean") and not n.type.dimensions)
                for d in n.declarators:
                    require(not d.dimensions and d.name not in self.vars)
                    fresh = f"v{len(self.vars)}"
                    if d.initializer is not None:
                        v, t = self.expr(d.initializer)
                        require(t == k)
                        add(f"{fresh}={v}")
                    self.vars[d.name] = (fresh, k)
            elif isinstance(n, tree.StatementExpression):
                add(self.write(n.expression))
            elif isinstance(n, tree.ReturnStatement):
                v, k = self.expr(n.expression)
                require(k == "int")
                add("return " + v)
            elif isinstance(n, tree.BreakStatement):
                require(self.depth > 0 and not n.goto)
                add("break")
            elif isinstance(n, tree.BlockStatement):
                lines.extend(self.stmts(n.statements, level))
            elif isinstance(n, tree.IfStatement):
                v, k = self.expr(n.condition)
                require(k == "boolean")
                add("if " + v + ":")
                lines.extend(self.stmts([n.then_statement], level + 1))
                if n.else_statement is not None:
                    add("else:")
                    lines.extend(self.stmts([n.else_statement], level + 1))
            elif isinstance(n, (tree.ForStatement, tree.WhileStatement)):
                if isinstance(n, tree.ForStatement):
                    c = n.control
                    require(
                        isinstance(c, tree.ForControl) and isinstance(c.init, tree.VariableDeclaration)
                    )
                    lines.extend(self.stmts([c.init], level))
                    cond = c.condition
                    updates = c.update or []
                else:
                    cond = n.condition
                    updates = []
                v, k = self.expr(cond)
                require(k == "boolean")
                add("while " + v + ":")
                add("    fuel -= 1")
                add("    if fuel < 0: raise Outside()")
                self.depth += 1
                lines.extend(self.stmts([n.body], level + 1))
                self.depth -= 1
                for u in updates:
                    add("    " + self.write(u))
            else:
                raise Outside()
        return lines or ["    " * level + "pass"]


def build(parameters, ast, mode):
    c = Compile(parameters)
    names = ", ".join(x for x, _ in c.vars.values())
    if mode == "program":
        lines = ["    fuel=8192", *c.stmts(ast, 1)]
    else:
        expr, kind = c.expr(ast)
        require(kind == mode)
        lines = ["    return " + expr]
    env = {
        "__builtins__": {},
        "i32": i32,
        "div": div,
        "rem": lambda a, b: i32(a - div(a, b) * b),
        "highest": highest,
        "popcount": lambda n: (n & 0xFFFFFFFF).bit_count(),
        "max": max,
        "min": min,
        "Outside": Outside,
    }
    exec(compile("def run(" + names + "):\n" + "\n".join(lines), "[typed Java bit kernel]", "exec"), env)
    return env["run"], c.saw_bits


def xor_metric(node, inputs):
    if not (
        isinstance(node, tree.MethodInvocation)
        and plain(node)
        and node.qualifier in ("Integer", "java.lang.Integer")
        and node.member == "bitCount"
        and len(node.arguments) == 1
    ):
        return False
    expr = node.arguments[0]
    return (
        isinstance(expr, tree.BinaryOperation)
        and plain(expr)
        and expr.operator == "^"
        and {var(expr.operandl), var(expr.operandr)} == set(inputs)
    )


def var(n):
    return n.member if isinstance(n, tree.MemberReference) and not n.qualifier and plain(n) else None


def literal(n, value):
    return isinstance(n, tree.Literal) and plain(n) and n.value == str(value)


def bit_predicate(n, names, op, literal_value):
    if (
        isinstance(n, tree.BinaryOperation)
        and plain(n)
        and n.operator == op
        and literal(n.operandr, literal_value)
    ):
        return var(n.operandl) in names and var(n.operandl)


def scan_xor(method, params):
    body = method.body
    if len(params) != 2:
        return False
    if len(body) == 1 and isinstance(body[0], tree.ReturnStatement):
        return xor_metric(body[0].expression, params)
    if (
        len(body) != 3
        or not isinstance(body[0], tree.LocalVariableDeclaration)
        or len(body[0].declarators) != 1
    ):
        return False
    decl = body[0]
    d = decl.declarators[0]
    if (
        decl.type.name != "int"
        or decl.type.dimensions
        or d.dimensions
        or not literal(d.initializer, 0)
        or not isinstance(body[2], tree.ReturnStatement)
        or var(body[2].expression) != d.name
        or not isinstance(body[1], tree.WhileStatement)
    ):
        return False
    cond = body[1].condition
    if not (
        isinstance(cond, tree.BinaryOperation)
        and plain(cond)
        and cond.operator == "||"
        and {bit_predicate(t, params, "!=", 0) for t in (cond.operandl, cond.operandr)} == set(params)
    ):
        return False

    def block(n):
        return n.statements if isinstance(n, tree.BlockStatement) else [n]

    stmts = block(body[1].body)
    if (
        len(stmts) != 3
        or not isinstance(stmts[0], tree.IfStatement)
        or stmts[0].else_statement is not None
    ):
        return False
    test = stmts[0].condition
    if not (
        isinstance(test, tree.BinaryOperation)
        and plain(test)
        and test.operator == "!="
        and {bit_predicate(t, params, "&", 1) for t in (test.operandl, test.operandr)} == set(params)
    ):
        return False
    count = block(stmts[0].then_statement)
    if len(count) != 1 or not isinstance(count[0], tree.StatementExpression):
        return False
    u = count[0].expression
    if not (
        isinstance(u, tree.MemberReference)
        and not u.qualifier
        and not u.selectors
        and u.member == d.name
        and (u.prefix_operators or []) + (u.postfix_operators or []) == ["++"]
    ):
        return False
    shifts = set()
    for stmt in stmts[1:]:
        if not isinstance(stmt, tree.StatementExpression) or not isinstance(
            stmt.expression, tree.Assignment
        ):
            return False
        e = stmt.expression
        dest = var(e.expressionl)
        if e.type == ">>>=" and literal(e.value, 1):
            shifts.add(dest)
        elif e.type == "=" and bit_predicate(e.value, [dest], ">>>", 1) == dest and dest is not None:
            shifts.add(dest)
        else:
            return False
    return shifts == set(params)


def prove_xor(verifier, testing, rhs, applies, box, out):
    params = verifier.program.parameters
    require(scan_xor(verifier.program.method, params))
    count = None
    for t in necessary_conjuncts(testing):
        if not isinstance(t, tree.BinaryOperation) or t.operator != "==" or not plain(t):
            continue
        for a, b in ((t.operandl, t.operandr), (t.operandr, t.operandl)):
            if (
                not isinstance(b, tree.MemberReference)
                or b.qualifier
                or b.selectors
                or b.postfix_operators
                or {var(a), b.member} != set(params)
            ):
                continue
            if not b.prefix_operators:
                count = 0
            elif b.prefix_operators == ["~"]:
                count = 32
    require(xor_metric(rhs, params) or (count is not None and literal(rhs, count)))
    require(
        (out.minimum is None or out.minimum <= (0 if count is None else count))
        and (out.maximum is None or out.maximum >= (32 if count is None else count))
    )
    points = set([-1, 0, 1])
    for lo, hi in box.values():
        points.update([lo, hi, ~lo, ~hi])
    for vals in product(
        *(
            sorted((x for x in points if lo <= x <= hi), key=lambda v: (abs(v), v < 0))
            for lo, hi in box.values()
        )
    ):
        if applies(*vals):
            expected = ((vals[0] ^ vals[1]) & 0xFFFFFFFF).bit_count()
            return dict(zip(params, vals)), expected
    raise Outside()


def verify_bits(verifier, scenario, started):
    p, s = verifier.program, verifier.spec
    loops = (tree.ForStatement, tree.WhileStatement)
    nested = (
        (2 <= len(p.parameters) <= 3 or "while" in p.source or "boolean" in p.source)
        and p.source.count("for") + p.source.count("while") >= 2
        and any(
            isinstance(n, loops) and any(isinstance(x, loops) for x in parents)
            for parents, n in p.method
        )
    )
    if (
        p.return_type != "int"
        or not 1 <= len(p.parameters) <= 3
        or set(p.parameters.values()) != {"int"}
        or (
            not nested
            and ">>" not in p.source
            and "<<" not in p.source
            and "bitCount" not in p.source
            and "highestOneBit" not in p.source
        )
        or list(p.parameters.items()) != [(k, v.type) for k, v in s.inputs.items()]
        or p.method_name != s.method
        or "static" not in (p.method.modifiers or ())
        or any(v.varargs or v.type.dimensions for v in p.method.parameters)
        or len(s.outputs) != 1
        or p.tree.imports
        or p.tree.package
        or p.class_name in ("Integer", "Math", "java")
        or set(p.parameters) & {"Integer", "Math", "java"}
        or len(p.tree.types) != 1
        or any(not isinstance(m, tree.MethodDeclaration) for m in p.class_decl.body)
    ):
        return None
    name, out = next(iter(s.outputs.items()))
    projection = out.source or ("return" if name == "return_value" else name)
    if out.type != "int" or projection != "return":
        return None
    try:
        testing = parse_expression(scenario.testing_condition)
        d = parse_expression(scenario.defining_condition)
        require(isinstance(d, tree.BinaryOperation) and d.operator == "==" and plain(d))
        lhs, rhs = d.operandl, d.operandr

        def output(v):
            return (
                isinstance(v, tree.MemberReference) and plain(v) and not v.qualifier and v.member == name
            )

        if output(rhs):
            lhs, rhs = rhs, lhs
        require(output(lhs) and name not in p.parameters)
        for root in (testing, rhs):
            for _, op in root.filter(tree.BinaryOperation):
                if op.operator in ("/", "%"):
                    require(
                        isinstance(op.operandr, tree.Literal)
                        and plain(op.operandr)
                        and re.fullmatch(r"[1-9][0-9]*", op.operandr.value)
                    )
        applies, _ = build(p.parameters, testing, "boolean")
        expected, _ = build(p.parameters, rhs, "int")
        actual, has_bits = build(p.parameters, p.method.body, "program")
        require(has_bits or nested)
        require(
            not any(
                d.name in ("Integer", "Math", "java")
                for _, d in p.method.filter(tree.VariableDeclarator)
            )
        )
        dispatch = IntervalDispatch(p, s, set())
        box = dict(dispatch.bounds)
        require(
            all(
                type(lo) is int and type(hi) is int and -(1 << 31) <= lo <= hi < (1 << 31)
                for lo, hi in box.values()
            )
        )
        for t in necessary_conjuncts(testing):
            cmp = dispatch.comparison(t)
            if cmp:
                n, op, v = cmp
                box[n] = dispatch.restrict(box[n], op, v)
        grid = prod(max(0, b - a + 1) for a, b in box.values())
        require(grid > 0)
        prep = perf_counter_ns()
        if grid > 8192:
            sample, result = prove_xor(verifier, testing, rhs, applies, box, out)
            msg = "BIT_RECURRENCE: full input domain proved by the unsigned low-bit difference recurrence; one representative concolic execution is recorded."
        else:
            first = None
            count = 0
            for values in product(*(range(lo, hi + 1) for lo, hi in box.values())):
                if not applies(*values):
                    continue
                got = actual(*values)
                require(
                    type(got) is int
                    and got == expected(*values)
                    and (out.minimum is None or got >= out.minimum)
                    and (out.maximum is None or got <= out.maximum)
                )
                if first is None:
                    first = (dict(zip(p.parameters, values)), got)
                count += 1
            require(count > 0)
            sample, result = first
            tag = "FINITE_BIT_ENUMERATION" if has_bits else "FINITE_GRID_ENUMERATION"
            msg = f"{tag}: {count} admitted inputs checked from {grid} box positions; one representative concolic execution is recorded."
        run = verifier.executor.execute(sample)
        require(not run.exception and not run.truncated and run.concrete_outputs.get(name) == result)
        dynamic_end = perf_counter_ns()
        symbolic = ExpressionEngine(verifier.types)
        region = z3.simplify(z3.And(verifier.domain, symbolic.evaluate(testing, verifier.input_symbols)))
        expression = symbolic.evaluate(rhs, verifier.input_symbols)
        if type(expression) is int:
            expression = z3.BitVecVal(expression, 32)
        require(z3.is_bv(expression) and expression.size() == 32)
        path = PathRecord(
            1,
            sample,
            region,
            z3_text(region),
            {name: expression},
            {name: expression_source(rhs)},
            run.trace,
            run.loop_iterations,
            False,
            None,
        )
        done = perf_counter_ns()

        return ScenarioResult(
            scenario.id,
            Judgment("sound", "Actual Java int kernel agrees pointwise with D."),
            Judgment(
                "complete",
                "The equality fixes one output for every admitted input, and every required value is reached.",
            ),
            "complete",
            [path],
            [msg],
            (done - started) / 1e6,
            0,
            {
                "dynamic_execution": (dynamic_end - prep - run.symbolic_ns) / 1e6,
                "path_derivation": (prep - started + run.symbolic_ns + done - dynamic_end) / 1e6,
                "smt_solving": 0.0,
            },
        )
    except (
        Outside,
        ArithmeticError,
        FSFToolError,
        KeyError,
        NameError,
        SyntaxError,
        ValueError,
        TypeError,
        RecursionError,
    ):
        return None

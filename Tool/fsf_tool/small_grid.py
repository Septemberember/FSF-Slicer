from time import perf_counter_ns

import z3
from javalang import tree as jt

from .bounded_kernel import Outside, integer_literal, member, require
from .errors import FSFToolError
from .expression import effective_bounds, parse_expression, type_to_string, z3_text
from .models import Judgment, PathRecord, ScenarioResult


def i32(n):
    return n if -2147483648 <= n <= 2147483647 else (n + 2147483648) % 4294967296 - 2147483648


def div(a, b):
    q = abs(a) // abs(b)
    return i32(-q if (a < 0) != (b < 0) else q)


def rem(a, b):
    return i32(a - div(a, b) * b)


def literal(n):
    val = integer_literal(n)
    require(val.kind == "int" and not n.selectors and not n.postfix_operators)
    return int(n.value)


def plain(n):
    return not any(getattr(n, k, None) for k in ("prefix_operators", "postfix_operators", "selectors"))


class Emitter:
    def __init__(self, names):
        self.names = {n: f"v{i}" for i, n in enumerate(names)}
        self.next = len(self.names)
        self.lines = []

    def expression(self, n):
        require(not getattr(n, "selectors", None) and not getattr(n, "postfix_operators", None))
        kind = "int"
        if isinstance(n, jt.Literal):
            if n.value in ("true", "false"):
                kind, code = "boolean", str(n.value == "true")
            else:
                code = str(literal(n))
        elif isinstance(n, jt.MemberReference):
            require(not n.qualifier and n.member in self.names)
            code = self.names[n.member]
        elif isinstance(n, jt.MethodInvocation):
            require(
                n.qualifier == "Math"
                and n.member in ("min", "max")
                and len(n.arguments) == 2
                and not n.type_arguments
            )
            a, b = [self.get(x, "int") for x in n.arguments]
            code = f"{n.member}({a},{b})"
        elif isinstance(n, jt.TernaryExpression):
            c = self.get(n.condition, "boolean")
            kind, a = self.expression(n.if_true)
            b = self.get(n.if_false, kind)
            code = f"({a} if {c} else {b})"
        elif isinstance(n, jt.BinaryOperation):
            k, a = self.expression(n.operandl)
            b = self.get(n.operandr, k)
            op = n.operator
            if op in ("&&", "||"):
                require(k == "boolean")
                kind, code = "boolean", f"({a} {'and' if op == '&&' else 'or'} {b})"
            elif op in ("<", "<=", ">", ">=", "==", "!="):
                require(k == "int" or op in ("==", "!="))
                kind, code = "boolean", f"({a} {op} {b})"
            else:
                require(k == "int")
                code = self.arithmetic(a, op, b)
        else:
            raise Outside()
        for op in reversed(getattr(n, "prefix_operators", None) or []):
            if op == "!" and kind == "boolean":
                code = f"(not {code})"
            elif op == "-" and kind == "int":
                code = f"i32(-{code})"
            else:
                require(op == "+" and kind == "int")
        return kind, code

    def get(self, n, k):
        kind, code = self.expression(n)
        require(k == kind)
        return code

    @staticmethod
    def arithmetic(a, op, b):
        if op in ("/", "%"):
            return f"{'div' if op == '/' else 'rem'}({a},{b})"
        require(op in ("+", "-", "*", "^", "|", "&"))
        return f"i32({a} {op} {b})"

    def write(self, level, code):
        self.lines.append("    " * level + code)

    def block(self, level, stmts):
        old = self.names.copy()
        for n in stmts:
            self.stmt(level, n)
        if not stmts:
            self.write(level, "pass")
        self.names = old

    def body(self, level, n):
        self.block(level, n.statements if isinstance(n, jt.BlockStatement) else [n])

    def update(self, level, n):
        if isinstance(n, jt.MemberReference):
            ops = (n.prefix_operators or []) + (n.postfix_operators or [])
            require(
                ops in (["++"], ["--"])
                and not n.qualifier
                and not n.selectors
                and n.member in self.names
            )
            v = self.names[n.member]
            rhs = self.arithmetic(v, "+" if ops == ["++"] else "-", "1")
        else:
            require(isinstance(n, jt.Assignment) and member(n.expressionl) in self.names)
            v = self.names[member(n.expressionl)]
            rhs = self.get(n.value, "int")
            if n.type != "=":
                require(n.type in ("+=", "-=", "*=", "/=", "%="))
                rhs = self.arithmetic(v, n.type[0], rhs)
        self.write(level, f"{v}={rhs}")

    def stmt(self, level, n):
        require(not getattr(n, "label", None))
        if isinstance(n, jt.VariableDeclaration):
            require(type_to_string(n.type) == "int")
            for d in n.declarators:
                require(not d.dimensions and d.name not in self.names)
                val = self.get(d.initializer, "int")
                v = f"v{self.next}"
                self.next += 1
                self.names[d.name] = v
                self.write(level, f"{v}={val}")
        elif isinstance(n, jt.StatementExpression):
            self.update(level, n.expression)
        elif isinstance(n, jt.ReturnStatement):
            self.write(level, f"return {self.get(n.expression, 'int')}, initial-fuel")
        elif isinstance(n, jt.IfStatement):
            self.write(level, f"if {self.get(n.condition, 'boolean')}:")
            self.body(level + 1, n.then_statement)
            if n.else_statement:
                self.write(level, "else:")
                self.body(level + 1, n.else_statement)
        elif isinstance(n, (jt.ForStatement, jt.WhileStatement)):
            old = self.names.copy()
            update = []
            if isinstance(n, jt.ForStatement):
                require(
                    isinstance(n.control, jt.ForControl)
                    and isinstance(n.control.init, jt.VariableDeclaration)
                )
                self.stmt(level, n.control.init)
                cond = n.control.condition
                update = n.control.update or []
            else:
                cond = n.condition
            self.write(level, f"while {self.get(cond, 'boolean')}:")
            self.write(level + 1, "fuel-=1")
            self.write(level + 1, "if fuel<0: raise Outside()")
            self.body(level + 1, n.body)
            for item in update:
                self.update(level + 1, item)
            self.names = old
        elif isinstance(n, jt.BlockStatement):
            self.block(level, n.statements)
        else:
            raise Outside()


def env():
    return {
        "__builtins__": {},
        "min": min,
        "max": max,
        "i32": i32,
        "div": div,
        "rem": rem,
        "Outside": Outside,
    }


def singleton_or_box(n, out, emitter, lo, hi):
    require(isinstance(n, jt.BinaryOperation) and plain(n))
    if n.operator == "==":
        for a, b in [(n.operandl, n.operandr), (n.operandr, n.operandl)]:
            if member(a) == out:
                value = emitter.get(b, "int")
                return eval("lambda v0: " + value, env()), None
    stack = [n]
    while stack:
        node = stack.pop()
        if not isinstance(node, jt.BinaryOperation) or not plain(node):
            continue
        if node.operator == "&&":
            stack.extend((node.operandl, node.operandr))
            continue
        for a, b, reverse in [
            (node.operandl, node.operandr, False),
            (node.operandr, node.operandl, True),
        ]:
            if member(a) != out or not isinstance(b, jt.Literal) or not plain(b):
                continue
            v = literal(b)
            op = node.operator
            if reverse:
                op = {"<": ">", ">": "<", "<=": ">=", ">=": "<="}.get(op, op)
            if op == "<":
                hi = min(hi, v - 1)
            elif op == "<=":
                hi = min(hi, v)
            elif op == ">":
                lo = max(lo, v + 1)
            elif op == ">=":
                lo = max(lo, v)
    require(0 <= hi - lo <= 255)
    return None, range(lo, hi + 1)


def verify_small_grid(verifier, scenario, started):
    p, s = verifier.program, verifier.spec
    if (
        p.method_name != s.method
        or "for" not in p.source
        or len(s.inputs) != 1
        or len(s.outputs) != 1
        or p.return_type != "int"
    ):
        return None
    try:
        x, inp = next(iter(s.inputs.items()))
        y, out = next(iter(s.outputs.items()))
        require(
            p.parameters == {x: "int"}
            and not p.method.parameters[0].varargs
            and inp.type == out.type == "int"
        )
        require(out.source == "return" or out.source is None and y == "return_value")
        require(
            "static" in p.method.modifiers
            and not p.method.modifiers & {"native", "synchronized", "abstract"}
            and not p.tree.package
            and not p.tree.imports
            and not p.class_decl.extends
            and not p.class_decl.implements
            and len(p.tree.types) == 1
            and all(isinstance(t, jt.MethodDeclaration) for t in p.class_decl.body)
            and p.class_name != "Math"
            and x != "Math"
            and not any(n.name == "Math" for _, n in p.method.filter(jt.VariableDeclarator))
        )
        require(
            any(
                isinstance(n, (jt.ForStatement, jt.WhileStatement))
                and any(isinstance(t, jt.ForStatement) for t in path)
                for path, n in p.method
            )
        )
        lo, hi = effective_bounds(inp, s.config)
        require(-(2**31) <= lo <= hi < 2**31 and hi - lo < 4096)
        dylo, dyhi = (
            out.minimum if out.minimum is not None else -(2**31),
            out.maximum if out.maximum is not None else 2**31 - 1,
        )
        tx = Emitter([x])
        guard = tx.get(parse_expression(scenario.testing_condition), "boolean")
        test = eval("lambda v0: " + guard, env())
        d = parse_expression(scenario.defining_condition)
        for _, op in d.filter(jt.BinaryOperation):
            if op.operator in ("/", "%"):
                require(
                    isinstance(op.operandr, jt.Literal)
                    and plain(op.operandr)
                    and literal(op.operandr) != 0
                )
        choose, box = singleton_or_box(d, y, tx, dylo, dyhi)
        dy = Emitter([x, y])
        allows = eval("lambda v0,v1: " + dy.get(d, "boolean"), env())
        tx.write(0, "def run(v0,initial):")
        tx.write(1, "fuel=initial")
        tx.block(1, p.method.body)
        tx.write(1, "raise Outside()")
        scope = env()
        exec("\n".join(tx.lines), scope)
        run = scope["run"]
        got = set()
        want = {}
        bad = None
        groups = []
        fuel = 1_500_000
        time_run = perf_counter_ns()
        for xval in range(lo, hi + 1):
            if not test(xval):
                continue
            val, steps = run(xval, min(8192, fuel))
            fuel -= steps
            got.add(val)
            if bad is None and not (dylo <= val <= dyhi and allows(xval, val)):
                bad = {x: xval}
            candidates = (choose(xval),) if choose else box
            for v in candidates:
                if dylo <= v <= dyhi and allows(xval, v):
                    want.setdefault(v, xval)
            if groups and groups[-1][1] + 1 == xval and groups[-1][2] == val:
                groups[-1][1] = xval
            else:
                groups.append([xval, xval, val, steps])
        finished_run = perf_counter_ns()
        require(groups)
        sym = verifier.input_symbols[x]
        paths = []
        for i, (a, b, v, steps) in enumerate(groups, 1):
            pred = sym == a if a == b else z3.And(sym >= a, sym <= b)
            value = z3.BitVecVal(v, 32)
            paths.append(
                PathRecord(
                    i,
                    {x: a},
                    pred,
                    z3_text(pred),
                    {y: value},
                    {y: z3_text(value)},
                    [f"EXACT_SMALL_GRID_REGION: {x} in [{a}, {b}], witness {a}"],
                    steps,
                    False,
                    None,
                )
            )
    except (Outside, FSFToolError, ArithmeticError, ValueError):
        return None
    missing = next((v for v in want if v not in got), None)
    sound = (
        Judgment("sound", "All admitted inputs meet the defining relation and output bounds.")
        if bad is None
        else Judgment(
            "unsound",
            "The observed return violates the defining relation or its bounds.",
            bad,
        )
    )
    complete = (
        Judgment("complete", "All permitted outputs were reached.")
        if missing is None
        else Judgment(
            "incomplete",
            "A specified output is absent from the observed image.",
            {y: missing, x: want[missing]},
        )
    )
    end = perf_counter_ns()
    return ScenarioResult(
        scenario.id,
        sound,
        complete,
        "complete",
        paths,
        ["EXACT_SMALL_GRID_REGION: complete bounded enumeration with contiguous equal-return regions."],
        (end - started) / 1e6,
        0,
        {
            "dynamic_execution": (finished_run - time_run) / 1e6,
            "path_derivation": (time_run - started + end - finished_run) / 1e6,
            "smt_solving": 0.0,
        },
    )

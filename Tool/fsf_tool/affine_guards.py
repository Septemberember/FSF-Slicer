import math
from javalang import tree
from .expression import parse_expression, ExpressionEngine, effective_bounds
from .errors import FSFToolError
from .decision_tree import OutsideFragment
from .java_parser import walk_nodes

MIN, MAX = -(1 << 31), (1 << 31) - 1
FLIP = {"<": ">", "<=": ">=", ">": "<", ">=": "<=", "==": "==", "!=": "!="}
NEGATE = {"<": ">=", "<=": ">", ">": "<=", ">=": "<", "==": "!=", "!=": "=="}


def require(test):
    if not test:
        raise OutsideFragment


def wrap(n):
    return ((n - MIN) & 0xFFFFFFFF) + MIN


def affine(c, terms=()):
    return ("int", wrap(c), tuple(sorted((k, wrap(v)) for k, v in terms if wrap(v))))


def constant(a):
    return a[0] == "int" and not a[2]


def floating(a):
    if a[0] == "double":
        return a
    require(a[0] == "int")
    return ("double", float(a[1]).hex()) if constant(a) else ("double", "cast", a)


def combine(a, op, b):
    if a[0] == "double" or b[0] == "double":
        require(op in ("+", "-", "*", "/"))
        return ("double", op, floating(a), floating(b))
    require(a[0] == b[0] == "int")
    if op in ("+", "-"):
        sign = 1 if op == "+" else -1
        out = dict(a[2])
        for name, v in b[2]:
            out[name] = out.get(name, 0) + sign * v
        return affine(a[1] + sign * b[1], out.items())
    if op == "*":
        if constant(a):
            a, b = b, a
        require(constant(b))
        return affine(a[1] * b[1], ((n, v * b[1]) for n, v in a[2]))
    if (
        op == "%"
        and constant(b)
        and b[1] > 0
        and not b[1] & (b[1] - 1)
        and a[1] % b[1] == 0
        and all(v % b[1] == 0 for _, v in a[2])
    ):
        return affine(0)
    raise OutsideFragment


def plain(n):
    return not any(getattr(n, k, None) for k in ("selectors", "postfix_operators", "prefix_operators"))


class ScalarFacts:
    def __init__(self, program, spec):
        self.env = {n: affine(0, [(n, 1)]) for n in program.parameters}
        self.types = dict(program.parameters)
        self.ranges = {self.env[n]: effective_bounds(v, spec.config) for n, v in spec.inputs.items()}
        require(all(MIN <= lo <= hi <= MAX for lo, hi in self.ranges.values()))
        self.facts = {}
        self.choices, self.proofs = {}, []

    def value(self, x):
        if isinstance(x, tree.Literal):
            require(not x.selectors and not x.postfix_operators)
            require(all(p in ("+", "-") for p in x.prefix_operators or []))
            engine = ExpressionEngine({})
            k = engine.kind(x)
            val = engine.evaluate(x, {})
            if k == "int":
                return affine(val)
            if k == "boolean":
                return ("boolean", val)
            require(k == "double" and math.isfinite(val))
            return ("double", val.hex())
        require(plain(x))
        if isinstance(x, tree.MemberReference) and not x.qualifier:
            return self.env[x.member]
        if (
            isinstance(x, tree.Cast)
            and isinstance(x.type, tree.BasicType)
            and not x.type.dimensions
            and x.type.name == "double"
        ):
            return floating(self.value(x.expression))
        if isinstance(x, tree.BinaryOperation):
            return combine(self.value(x.operandl), x.operator, self.value(x.operandr))
        if isinstance(x, tree.TernaryExpression):
            a, b = self.value(x.if_true), self.value(x.if_false)
            require(a[0] == b[0])
            return a if self.decide(x.condition) else b
        raise OutsideFragment

    def atom(self, node):
        require(isinstance(node, tree.BinaryOperation) and node.operator in FLIP)
        require(not getattr(node, "postfix_operators", None) and not getattr(node, "selectors", None))
        prefix = getattr(node, "prefix_operators", None) or []
        require(all(p == "!" for p in prefix))
        a, b = self.value(node.operandl), self.value(node.operandr)
        op = node.operator
        if a[0] == "double" or b[0] == "double":
            a, b = floating(a), floating(b)
        else:
            require(a[0] == b[0] == "int")
        if constant(a) or (a[0] == "double" and len(a) == 2):
            a, op, b = b, FLIP[op], a
        return a, op, b, bool(len(prefix) % 2)

    def assume(self, node):
        if isinstance(node, tree.BinaryOperation) and node.operator == "&&" and plain(node):
            self.assume(node.operandl)
            self.assume(node.operandr)
            return
        a, op, b, negated = self.atom(node)
        self.facts[a, op, b] = not negated
        if a[0] == "double":
            if not negated and op in ("<", ">", "<=", ">="):
                self.facts[a, NEGATE[op], b] = False
            return
        if constant(b):
            n = b[1]
            if negated:
                op = NEGATE[op]
            lo, hi = self.ranges.get(a, (MIN, MAX))
            if op in (">", ">=", "=="):
                lo = max(lo, n + (op == ">"))
            if op in ("<", "<=", "=="):
                hi = min(hi, n - (op == "<"))
            require(lo <= hi)
            self.ranges[a] = lo, hi

    def limits(self, a):
        if constant(a):
            return a[1], a[1]
        low, high = MIN, MAX
        for x, (lo, hi) in self.ranges.items():
            if x[2] == a[2]:
                nlo = nhi = x[1]
                for name, coeff in x[2]:
                    lower, upper = self.ranges[affine(0, [(name, 1)])]
                    nlo += min(lower * coeff, upper * coeff)
                    nhi += max(lower * coeff, upper * coeff)
                if MIN <= nlo and nhi <= MAX:
                    lo, hi = max(lo, nlo), min(hi, nhi)
                delta = wrap(a[1] - x[1])
                if MIN <= lo + delta and hi + delta <= MAX:
                    low, high = max(low, lo + delta), min(high, hi + delta)
        lo = hi = a[1]
        for name, coeff in a[2]:
            lower, upper = self.ranges[affine(0, [(name, 1)])]
            lo += min(lower * coeff, upper * coeff)
            hi += max(lower * coeff, upper * coeff)
        if MIN <= lo and hi <= MAX:
            low, high = max(low, lo), min(high, hi)
        require(low <= high)
        return low, high

    def decide(self, x):
        if isinstance(x, (tree.Literal, tree.MemberReference)):
            value = self.value(x)
            require(value[0] == "boolean")
            return value[1]
        if isinstance(x, tree.BinaryOperation) and x.operator in ("&&", "||") and plain(x):
            left = self.decide(x.operandl)
            return (
                (left and self.decide(x.operandr))
                if x.operator == "&&"
                else (left or self.decide(x.operandr))
            )
        a, op, b, neg = self.atom(x)
        if (a, op, b) in self.facts:
            return neg != self.facts[a, op, b]
        if a[0] == "int" and constant(b):
            lo, hi = self.limits(a)
            n = b[1]
            yes = {
                "<": hi < n,
                ">": lo > n,
                "<=": hi <= n,
                ">=": lo >= n,
                "==": lo == hi == n,
                "!=": hi < n or lo > n,
            }
            if not (yes[op] or yes[NEGATE[op]]):
                if op in ("==", "!=") and a[2] and len(a[2]) == 1 and a[2][0][1] == 1:
                    name = a[2][0][0]
                    v = wrap(n - a[1])
                    for form, (lower, upper) in self.ranges.items():
                        if len(form[2]) == 1 and form[2][0][0] == name:
                            if not lower <= wrap(form[1] + v * form[2][0][1]) <= upper:
                                return neg != (op == "!=")
                raise OutsideFragment
            return neg != yes[op]
        if (
            len(a) == 4
            and a[1] in ("*", "/")
            and len(a[2]) == 3
            and a[2][1] == "cast"
            and len(a[3]) == 2
            and len(b) == 2
            and op in ("<", ">", "<=", ">=")
        ):
            c, target = float.fromhex(a[3][1]), float.fromhex(b[1])
            require(c > 0)
            lo, hi = self.limits(a[2][2])

            def test(k):
                value = float(k) * c if a[1] == "*" else float(k) / c
                return {
                    "<": value < target,
                    ">": value > target,
                    "<=": value <= target,
                    ">=": value >= target,
                }[op]

            require(test(lo) == test(hi))
            return neg != test(lo)
        raise OutsideFragment

    def assign(self, name, value):
        kind = self.types[name]
        if kind == "double":
            value = floating(value)
        require(kind == value[0])
        self.env[name] = value

    def visit(self, x):
        if x is None:
            return False
        if isinstance(x, tree.BlockStatement):
            return any(self.visit(stmt) for stmt in x.statements)
        if isinstance(x, tree.ReturnStatement):
            return True
        if isinstance(x, tree.LocalVariableDeclaration):
            require(isinstance(x.type, tree.BasicType) and not x.type.dimensions)
            for d in x.declarators:
                require(not d.dimensions and d.name not in self.types and d.initializer is not None)
                self.types[d.name] = x.type.name
                self.assign(d.name, self.value(d.initializer))
        elif isinstance(x, tree.StatementExpression):
            expr = x.expression
            if isinstance(expr, tree.Assignment):
                ref = expr.expressionl
                require(isinstance(ref, tree.MemberReference) and not ref.qualifier and plain(ref))
                val = self.value(expr.value)
                if expr.type != "=":
                    val = combine(self.env[ref.member], expr.type[:-1], val)
                self.assign(ref.member, val)
            elif isinstance(expr, tree.MemberReference) and not expr.qualifier and not expr.selectors:
                ops = (expr.prefix_operators or []) + (expr.postfix_operators or [])
                require(ops in (["++"], ["--"]))
                self.assign(expr.member, combine(self.env[expr.member], ops[0][0], affine(1)))
            else:
                require(
                    isinstance(expr, tree.MethodInvocation)
                    and expr.qualifier == "System.out"
                    and expr.member == "println"
                    and plain(expr)
                )
                require(all(not isinstance(n, tree.Assignment) and plain(n) for n in walk_nodes(expr)))
        elif isinstance(x, tree.IfStatement):
            yes = self.decide(x.condition)
            self.choices[id(x)] = yes
            self.proofs.append(
                dict(
                    line=x.position.line,
                    kind="IfStatement",
                    selected=yes,
                    obligation="Excluded arm contradicts normalized T and Java scalar ranges.",
                    result="unsat",
                )
            )
            return self.visit(x.then_statement if yes else x.else_statement)
        else:
            raise OutsideFragment
        return False


def scalar_dispatch(program, spec, scenario):
    if (
        program.return_type != "double"
        or not program.parameters
        or any(t != "int" for t in program.parameters.values())
        or program.parameters != {n: v.type for n, v in spec.inputs.items()}
    ):
        return None
    try:
        facts = ScalarFacts(program, spec)
        facts.assume(parse_expression(scenario.testing_condition))
        if any(facts.visit(x) for x in program.method.body) and facts.choices:
            return facts.choices, facts.proofs
    except (OutsideFragment, KeyError, ValueError, ArithmeticError, FSFToolError):
        pass
    return None

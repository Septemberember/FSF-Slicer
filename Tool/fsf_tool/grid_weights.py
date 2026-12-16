from javalang import tree

from .immutable_loop import necessary_conjuncts
from .interval_pruning import INVERSE
from .loop_summary import integer, member, plain, statements, update


ORDER = {"<": 1, "<=": 3, "==": 2, "!=": 5, ">=": 6, ">": 4}


class OrderFacts:
    def __init__(self, testing, box):
        self.box = box
        self.known = {}
        for term in necessary_conjuncts(testing):
            op = getattr(term, "operator", "")
            lhs, rhs = member(getattr(term, "operandl", None)), member(getattr(term, "operandr", None))
            if op not in ORDER or lhs not in box or rhs not in box:
                continue
            prefixes = getattr(term, "prefix_operators", None) or []
            if (
                any(s != "!" for s in prefixes)
                or getattr(term, "selectors", None)
                or getattr(term, "postfix_operators", None)
            ):
                continue
            mask = ORDER[INVERSE[op] if len(prefixes) % 2 else op]
            self.known[lhs, rhs] = self.known.get((lhs, rhs), 7) & mask
            reverse = (mask & 1) << 2 | (mask & 2) | (mask & 4) >> 2
            self.known[rhs, lhs] = self.known.get((rhs, lhs), 7) & reverse

    def choose(self, a, op, b, yes, no):
        a0, a1 = (a, a) if isinstance(a, int) else self.box[a]
        b0, b1 = (b, b) if isinstance(b, int) else self.box[b]
        mask = int(a0 < b1) | 2 * int(a0 <= b1 and b0 <= a1) | 4 * int(a1 > b0)
        mask &= 2 if a == b else self.known.get((a, b), 7)
        if not mask & ~ORDER[op]:
            return str(yes)
        if not mask & ORDER[op]:
            return str(no)
        return f"(({a} {op} {b}) ? {yes} : {no})"

    def minimum(self, a, b):
        if self.choose(a, "<", b, "yes", "no") == "no":
            return b
        return self.choose(a, "<=", b, a, b)


def shape(expr, names, alias):
    name = member(expr)
    if name in names:
        return name
    if name in alias:
        return alias[name]
    value = integer(expr)
    if value is not None:
        return value
    if isinstance(expr, tree.BinaryOperation) and plain(expr):
        return expr.operator, shape(expr.operandl, names, alias), shape(expr.operandr, names, alias)
    return None


def pairs(op, expr):
    if isinstance(expr, tuple) and expr[0] == op:
        return pairs(op, expr[1]) + pairs(op, expr[2])
    return [expr]


def zero_factor(node, names):
    if not isinstance(node, tree.BinaryOperation) or not plain(node):
        return False
    if node.operator == "||":
        return zero_factor(node.operandl, names) and zero_factor(node.operandr, names)
    return node.operator == "==" and any(
        member(x) in names and integer(y) == 0
        for x, y in ((node.operandl, node.operandr), (node.operandr, node.operandl))
    )


def filtered_sum(nodes, acc, outer, inner, testing, box):
    i, a, n = outer
    j, b, m = inner
    names = set(box) | {i, j}
    facts = OrderFacts(testing, box)
    alias = {}
    if nodes and isinstance(nodes[0], tree.VariableDeclaration):
        decl = nodes[0]
        if (
            not isinstance(decl.type, tree.BasicType)
            or decl.type.name != "int"
            or decl.type.dimensions
            or len(decl.declarators) != 1
        ):
            return None
        d = decl.declarators[0]
        expr = shape(d.initializer, names, {})
        if d.dimensions or d.name in names | {acc} or expr not in (("*", i, j), ("*", j, i)):
            return None
        alias[d.name] = expr
        nodes = nodes[1:]
    terms = []
    for guard in nodes:
        if not isinstance(guard, tree.IfStatement) or guard.else_statement is not None:
            return None
        branch = statements(guard.then_statement)
        if len(branch) != 1 or not isinstance(branch[0], tree.StatementExpression):
            return None
        action = branch[0].expression
        step = update(action)
        if step and step[0] == acc:
            weight = step[1]
        elif (
            isinstance(action, tree.Assignment)
            and member(action.expressionl) == acc
            and action.type == "+="
        ):
            weight = shape(action.value, names, alias)
        else:
            return None
        test = shape(guard.condition, names, alias)
        if not isinstance(test, tuple):
            return None
        op, left, right = test
        if (
            op == "=="
            and isinstance(weight, int)
            and a == b == 0
            and (
                (left in (i, j) and isinstance(right, str) and right in box)
                or (right in (i, j) and isinstance(left, str) and left in box)
            )
        ):
            axis, slot = (left, right) if left in (i, j) else (right, left)
            count, other = (n, m) if axis == i else (m, n)
            value = facts.choose(slot, "<", count, f"({weight} * {other})", "0")
        elif (
            a == b == 1
            and op == "<="
            and left in (i, j)
            and isinstance(right, str)
            and right in box
            and weight == left
        ):
            count, other = (n, m) if left == i else (m, n)
            cap = facts.minimum(right, count)
            if any(zero_factor(t, {other, count, right}) for t in necessary_conjuncts(testing)):
                value = "0"
            else:
                value = f"({other} * {cap} * ({cap} + 1) / 2)"
        elif a == b == 0 and weight == 1 and op == "==" and (left, right) in ((i, j), (j, i)):
            value = facts.minimum(n, m)
        elif (
            a == b == 0
            and weight == 1
            and (test in ((">", j, i), ("<", i, j), (">", i, j), ("<", j, i)))
        ):
            h, w = (n, m) if test in ((">", j, i), ("<", i, j)) else (m, n)
            k = facts.minimum(h, w)
            value = f"({k} * (2 * {w} - {k} - 1) / 2)"
        elif (
            a == b
            and weight == 1
            and op == "=="
            and right in (0, 1)
            and left in (("%", ("+", i, j), 2), ("%", ("+", j, i), 2))
        ):
            value = f"(({n} * {m} + {1 - right}) / 2)"
        elif (
            a == b == 1
            and op == "=="
            and right in (0, 1)
            and left in (("%", ("*", i, j), 2), ("%", ("*", j, i), 2))
            and weight in (("*", i, j), ("*", j, i))
        ):
            r, c = f"(({n} + 1) / 2)", f"(({m} + 1) / 2)"
            odd = f"({r} * {r} * {c} * {c})"
            all_products = f"(({n} * ({n} + 1) / 2) * ({m} * ({m} + 1) / 2))"
            value = f"({all_products} - {odd})" if right == 0 else odd
        elif (
            a == b == 0
            and weight == 1
            and set(pairs("||", test))
            == {("==", i, 0), ("==", i, ("-", n, 1)), ("==", j, 0), ("==", j, ("-", m, 1))}
        ):
            ri = facts.choose(n, ">", 2, f"({n} - 2)", "0")
            cj = facts.choose(m, ">", 2, f"({m} - 2)", "0")
            if box[n][0] >= 2 and box[m][0] >= 2:
                value = f"(2 * {n} + 2 * {m} - 4)"
            else:
                value = f"(({n} * {m}) - ({ri} * {cj}))"
        else:
            return None
        if value != "0":
            terms.append(value)
    return " + ".join(terms) or "0"

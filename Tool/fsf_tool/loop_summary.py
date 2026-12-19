from dataclasses import dataclass

from javalang import tree
import z3

from .expression import ExpressionEngine, cast_value


def plain(node):
    return not any(
        getattr(node, key, None) for key in ("prefix_operators", "postfix_operators", "selectors")
    )


def member(node):
    if isinstance(node, tree.MemberReference) and not node.qualifier and plain(node):
        return node.member
    return None


def integer(node):
    if not isinstance(node, tree.Literal) or node.selectors or node.postfix_operators:
        return None
    if any(op not in ("+", "-") for op in node.prefix_operators or []):
        return None
    engine = ExpressionEngine({})
    try:
        if engine.kind(node) == "int":
            return engine.evaluate(node, {})
    except ValueError:
        pass
    return None


def update(node):
    if isinstance(node, tree.MemberReference) and not node.selectors and not node.qualifier:
        ops = (node.prefix_operators or []) + (node.postfix_operators or [])
        if ops in (["++"], ["--"]):
            return node.member, 1 if ops == ["++"] else -1
    if isinstance(node, tree.Assignment):
        name = member(node.expressionl)
        value, operator = node.value, node.type
        if operator == "=" and isinstance(value, tree.BinaryOperation) and plain(value):
            if member(value.operandl) == name:
                operator, value = value.operator + "=", value.operandr
            elif value.operator == "+" and member(value.operandr) == name:
                operator, value = "+=", value.operandl
        amount = integer(value)
        if name and amount is not None and operator in ("+=", "-="):
            return name, amount if operator == "+=" else -amount
    return None


def guard(node, index):
    if not isinstance(node, tree.BinaryOperation) or not plain(node):
        return None
    left, right, op = node.operandl, node.operandr, node.operator
    threshold = integer(right)
    if member(left) == index and threshold is not None and op in ("<", "<=", ">", ">="):
        return op, threshold
    if (
        isinstance(left, tree.BinaryOperation)
        and plain(left)
        and left.operator == "%"
        and member(left.operandl) == index
        and integer(left.operandr) == 2
        and threshold in (-1, 0, 1)
        and op in ("==", "!=")
    ):
        return "remainder" + op, threshold
    return None


def statements(node):
    return node.statements if isinstance(node, tree.BlockStatement) else [node]


def collect(nodes, index, predicates, effects):
    for stmt in nodes:
        if isinstance(stmt, tree.IfStatement):
            test = guard(stmt.condition, index)
            if test is None or not collect(
                statements(stmt.then_statement), index, (*predicates, (*test, True)), effects
            ):
                return False
            if stmt.else_statement is not None and not collect(
                statements(stmt.else_statement), index, (*predicates, (*test, False)), effects
            ):
                return False
        elif isinstance(stmt, tree.BlockStatement):
            if not collect(stmt.statements, index, predicates, effects):
                return False
        elif isinstance(stmt, tree.StatementExpression):
            change = update(stmt.expression)
            if change is None or change[0] == index:
                return False
            effects.append((*change, predicates))
        else:
            return False
    return True


@dataclass(frozen=True)
class Loop:
    index: str
    bound: object
    ascending: bool
    effects: tuple
    inclusive: bool = False


def recognize(node, *, allow_inclusive=False):
    if isinstance(node, tree.WhileStatement):
        cond, body = node.condition, statements(node.body)
        if not body or not isinstance(body[-1], tree.StatementExpression):
            return None
        step, body = update(body[-1].expression), body[:-1]
    elif isinstance(node, tree.ForStatement) and isinstance(node.control, tree.ForControl):
        cond, body = node.control.condition, statements(node.body)
        if len(node.control.update or []) != 1:
            return None
        step = update(node.control.update[0])
    else:
        return None
    comparisons = ("<", ">", "<=", ">=") if allow_inclusive else ("<", ">")
    if not isinstance(cond, tree.BinaryOperation) or not plain(cond) or cond.operator not in comparisons:
        return None
    index = member(cond.operandl)
    ascending = cond.operator in ("<", "<=")
    if not index or step != (index, 1 if ascending else -1):
        return None
    bound = member(cond.operandr)
    if bound is None:
        bound = integer(cond.operandr)
    if bound is None or bound == index:
        return None
    effects = []
    if not collect(body, index, (), effects) or any(name == bound for name, _, _ in effects):
        return None
    return Loop(index, bound, ascending, tuple(effects), cond.operator in ("<=", ">="))


def wide(n):
    return z3.SignExt(32, n) if z3.is_bv(n) else n


def minimum(a, b):
    if type(a) is int and type(b) is int:
        return min(a, b)
    return z3.If(a <= b, a, b)


def maximum(a, b):
    if type(a) is int and type(b) is int:
        return max(a, b)
    return z3.If(a >= b, a, b)


def count(lo, hi, predicates):
    allowed = 0b1111
    complement = {"<": ">=", "<=": ">", ">": "<=", ">=": "<"}
    for op, k, selected in predicates:
        if op.startswith("remainder"):
            mask = {-1: 0b0010, 0: 0b0101, 1: 0b1000}[k]
            allowed &= mask if (op == "remainder==") == selected else 0b1111 ^ mask
        else:
            if not selected:
                op = complement[op]
            if op in ("<", "<="):
                hi = minimum(hi, k + int(op == "<="))
            else:
                lo = maximum(lo, k + int(op == ">"))
    if not predicates:
        return hi - lo

    def count_parities(left, right, mask):
        if mask == 0:
            return 0
        if mask == 3:
            return maximum(0, right - left)
        shift = int(mask == 1)
        return maximum(0, ((right + shift) >> 1) - ((left + shift) >> 1))

    negative, nonnegative = allowed & 3, allowed >> 2
    if negative == nonnegative:
        return count_parities(lo, hi, negative)
    return count_parities(lo, minimum(hi, 0), negative) + count_parities(maximum(lo, 0), hi, nonnegative)


def totals(loop, start, stop, env):
    lower, upper = (wide(start), wide(stop)) if loop.ascending else (wide(stop) + 1, wide(start) + 1)
    values = {}
    for name, amount, predicates in loop.effects:
        n = count(lower, upper, predicates)
        increment = cast_value("int", n * amount)
        values[name] = cast_value("int", values.get(name, env[name]) + increment)
    return values

from javalang import tree

from .errors import FSFToolError
from .expression import ExpressionEngine, INTEGER_TYPES, parse_expression
from .java_parser import walk_nodes

PRIMITIVES = INTEGER_TYPES | {"boolean", "double"}
NARROW = {"byte", "char", "short"}
NUMERIC = ("int", "long", "double")


def prefixes(node):
    if getattr(node, "selectors", None) or getattr(node, "postfix_operators", None):
        raise ValueError
    ops = tuple(getattr(node, "prefix_operators", None) or ())
    if any(op not in ("!", "~", "+", "-") for op in ops):
        raise ValueError
    return ops


def scalar(node, params):
    ops = prefixes(node)
    if isinstance(node, tree.MemberReference) and not node.qualifier and node.member in params:
        key, kind = ("parameter", node.member), params[node.member]
    elif isinstance(node, tree.Literal):
        key, kind = ("literal", node.value), ExpressionEngine({}).kind(node)
    elif (
        isinstance(node, tree.Cast)
        and isinstance(node.type, tree.BasicType)
        and not node.type.dimensions
    ):
        sub, _ = scalar(node.expression, params)
        kind = node.type.name
        key = "cast", kind, sub
    elif isinstance(node, tree.BinaryOperation):
        a, left = scalar(node.operandl, params)
        b, right = scalar(node.operandr, params)
        op = node.operator
        if op in {"==", "!=", "<", "<=", ">", ">=", "&&", "||"} or (
            op in {"&", "|", "^"} and left == right == "boolean"
        ):
            kind = "boolean"
        elif op in {"<<", ">>", ">>>"}:
            kind = "long" if left == "long" else "int"
        elif op in {"+", "-", "*", "/", "%", "&", "|", "^"}:
            kind = ExpressionEngine.promoted(left, right)
        else:
            raise ValueError
        key = "binary", op, a, b
    else:
        raise ValueError
    if kind not in PRIMITIVES:
        raise ValueError
    for op in reversed(ops):
        if op == "!":
            if kind != "boolean":
                raise ValueError
        elif kind not in PRIMITIVES - {"boolean"}:
            raise ValueError
        elif kind in NARROW:
            kind = "int"
    return (ops, key), kind


def erase_negation(key):
    ops, body = key
    n = 0
    while n < len(ops) and ops[n] == "!":
        n += 1
    return (ops[n:], body), n % 2


def selected_arm(condition, testing, params):
    root, polarity = erase_negation(scalar(condition, params)[0])
    if any(
        isinstance(n, (tree.MethodInvocation, tree.Assignment, tree.ClassCreator))
        or set(
            (getattr(n, "prefix_operators", None) or []) + (getattr(n, "postfix_operators", None) or [])
        )
        & {"++", "--"}
        for n in walk_nodes(testing)
    ):
        return None
    pending = [testing]
    while pending:
        term = pending.pop()
        try:
            key, kind = scalar(term, params)
        except (ValueError, FSFToolError):
            key, kind = None, None
        if kind == "boolean":
            pattern, sign = erase_negation(key)
            if pattern == root:
                return polarity == sign
        if isinstance(term, tree.BinaryOperation) and not prefixes(term) and term.operator == "&&":
            pending.extend((term.operandr, term.operandl))
    return None


def inactive_type(expr, program, params):
    if (
        isinstance(expr, tree.Cast)
        and not prefixes(expr)
        and isinstance(expr.type, tree.BasicType)
        and not expr.type.dimensions
    ):
        return expr.type.name
    if (
        isinstance(expr, tree.MethodInvocation)
        and not prefixes(expr)
        and expr.qualifier in (None, "", program.class_name)
    ):
        matches = [m for m in program.class_decl.methods if m.name == expr.member]
        if len(matches) == 1 and not program.class_decl.extends and not program.class_decl.implements:
            method = matches[0]
            if (
                "static" in method.modifiers
                and len(method.parameters) == len(expr.arguments)
                and not any(p.varargs for p in method.parameters)
                and isinstance(method.return_type, tree.BasicType)
                and not method.return_type.dimensions
            ):
                return method.return_type.name
        raise ValueError
    return scalar(expr, params)[1]


def specialize_ternary(program, expression, scenario):
    params = program.parameters
    try:
        if not isinstance(expression, tree.TernaryExpression) or prefixes(expression):
            return None
        selected = selected_arm(
            expression.condition, parse_expression(scenario.testing_condition), params
        )
        if selected is None:
            return None
        arm, discarded = (
            (expression.if_true, expression.if_false)
            if selected
            else (expression.if_false, expression.if_true)
        )
        _, kind = scalar(arm, params)
        other = inactive_type(discarded, program, params)
        if other not in PRIMITIVES:
            return None
        if kind == other:
            result_type = kind
        elif kind in NUMERIC and other in NUMERIC:
            result_type = max((kind, other), key=NUMERIC.index)
        else:
            return None
        if result_type != kind:
            arm = tree.Cast(type=tree.BasicType(name=result_type), expression=arm)
        proof = {
            "kind": "TernaryExpression",
            "method": "identical necessary scenario conjunct",
            "selected": selected,
            "arm_type": kind,
            "conditional_type": result_type,
            "result": "equivalent_on_scenario",
        }
        return tree.ReturnStatement(expression=arm), proof
    except (FSFToolError, ValueError, ArithmeticError):
        return None

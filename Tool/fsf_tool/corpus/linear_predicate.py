import re

from javalang import tree as jt

from fsf_tool.errors import FSFToolError
from fsf_tool.expression import parse_expression
from fsf_tool.java_frontend import expression_source


def _plain(node):
    return not any(
        getattr(node, k, None)
        for k in ("selectors", "postfix_operators", "qualifier")
    )


def _term(node, parameters):
    if not _plain(node):
        return None
    prefix = getattr(node, "prefix_operators", None) or []
    if isinstance(node, jt.Literal):
        if prefix not in ([], ["-"]) or not re.fullmatch(
            r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?", node.value
        ):
            return None
        return ("literal", "".join(prefix) + node.value)
    if prefix:
        return None
    if isinstance(node, jt.MemberReference) and node.member in parameters:
        return ("parameter", node.member)
    if isinstance(node, jt.BinaryOperation) and node.operator in {"+", "-", "*", "/", "%"}:
        left = _term(node.operandl, parameters)
        right = _term(node.operandr, parameters)
        if left is None or right is None:
            return None
        if node.operator in {"/", "%"} and (
            right[0] != "literal" or not re.fullmatch(r"-?[1-9][0-9]*", right[1])
        ):
            return None
        return (node.operator, left, right)
    return None


def _predicate(node, parameters):
    if not isinstance(node, jt.BinaryOperation) or not _plain(node):
        return None
    if node.operator not in {"==", "!=", "<", "<=", ">", ">="}:
        return None
    prefix = getattr(node, "prefix_operators", None) or []
    if any(p != "!" for p in prefix):
        return None
    left = _term(node.operandl, parameters)
    right = _term(node.operandr, parameters)
    if left is None or right is None:
        return None
    if node.operator in {"==", "!="} and left > right:
        left, right = right, left
    return (node.operator, left, right), bool(len(prefix) % 2)


def specialize_return(program, testing):
    body = program.method.body
    if not body or len(body) != 1 or not isinstance(body[0], jt.ReturnStatement):
        return None
    stmt = body[0]
    params = program.parameters
    src = program.source
    if (
        stmt.label
        or not program.tokens
        or "\\u" in src
        or any(v not in {"int", "double"} for v in params.values())
        or any(p.varargs for p in program.method.parameters)
    ):
        return None
    expr = stmt.expression
    conditional = isinstance(expr, jt.TernaryExpression)
    if conditional:
        if (
            program.return_type not in {"int", "double"}
            or not _plain(expr)
            or getattr(expr, "prefix_operators", None)
            or _term(expr.if_true, params) is None
            or _term(expr.if_false, params) is None
        ):
            return None
    elif program.return_type != "boolean":
        return None
    guard = expr.condition if conditional else expr
    predicate = _predicate(guard, params)
    if predicate is None:
        return None
    try:
        assumption = _predicate(parse_expression(testing), params)
    except FSFToolError:
        return None
    if assumption is None or assumption[0] != predicate[0]:
        return None
    selected = assumption[1] == predicate[1]
    replacement = (
        expression_source(expr.if_true if selected else expr.if_false)
        if conditional
        else str(selected).lower()
    )
    tokens = iter(program.tokens)
    start = next((t for t in tokens if t.position == stmt.position), None)
    end = next((t for t in tokens if t.value == ";"), None)
    if start is None or start.value != "return" or end is None:
        return None
    lines = src.split("\n")

    def at(token):
        row, col = token.position
        return sum(len(line) + 1 for line in lines[:row - 1]) + col - 1

    begin, finish = at(start), at(end)
    if not src.startswith("return", begin) or not src.startswith(";", finish):
        return None
    proof = dict(
        line=start.position.line,
        kind="select_arm" if conditional else "fold_predicate",
        testing=testing,
        guard=expression_source(guard),
        selected=selected,
        replacement=replacement,
    )
    return src[:begin] + "return " + replacement + src[finish:], proof

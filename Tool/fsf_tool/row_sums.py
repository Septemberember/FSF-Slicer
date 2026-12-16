from javalang import tree
from .expression import parse_expression
from .grid_weights import OrderFacts, shape
from .loop_summary import statements, update


def _add(acc, value):
    return tree.StatementExpression(expression=parse_expression(f"{acc} += {value}"))


def _when(condition, action):
    return tree.IfStatement(condition=parse_expression(condition), then_statement=action)


def specialize_rows(body, acc, outer, inner, column_body, testing, box, ids):
    i, a, n = outer
    j, b, m = inner
    if a != b or m == i:
        return None
    facts = OrderFacts(testing, box)
    names = set(box) | {i, j}
    residual = []
    for statement in column_body:
        if not isinstance(statement, tree.IfStatement) or statement.else_statement is not None:
            return None
        original_update = statements(statement.then_statement)
        if len(original_update) != 1 or not isinstance(original_update[0], tree.StatementExpression):
            return None
        step = update(original_update[0].expression)
        pred = shape(statement.condition, names, {})
        if not step or step[0] != acc or not isinstance(pred, tuple):
            return None
        op, left, right = pred
        weight = step[1]
        if op == "==" and a == 0:
            if left not in (i, j):
                left, right = right, left
            if left == i and right == j or left == j and right == i:
                residual.append(_when(f"{i} < {m}", _add(acc, weight)))
            elif left == i and isinstance(right, str) and right in box:
                residual.append(_when(f"{i} == {right}", _add(acc, f"({weight} * {m})")))
            elif left == j and isinstance(right, str) and right in box:
                status = facts.choose(right, "<", m, "yes", "no")
                if status != "no":
                    action = _add(acc, weight)
                    residual.append(action if status == "yes" else _when(f"{right} < {m}", action))
            else:
                return None
        elif a == 0 and op in ("<", ">") and {left, right} == {i, j}:
            above = (left == j) == (op == ">")
            if above:
                residual.append(_when(f"{i} + 1 < {m}", _add(acc, f"({weight} * ({m} - {i} - 1))")))
            else:
                residual.append(_add(acc, f"({weight} * ({m} < {i} ? {m} : {i}))"))
        else:
            return None
    if not residual:
        return None
    loop = tree.ForStatement(control=body[-2].control, body=tree.BlockStatement(statements=residual))
    origins = {id(item) for _, item in body[-2] if id(item) in ids}
    proof = dict(
        kind="row_sum",
        result="equivalent_on_scenario",
        bounds=box,
        evidence="The original outer for executes unchanged. For each row, additive int updates are multiplied by their exact column count, modulo 2^32.",
    )
    return [body[-3], loop, body[-1]], {id(loop): origins}, proof

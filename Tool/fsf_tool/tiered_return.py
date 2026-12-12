import operator

from javalang import tree

from .expression import cast_value, parse_expression
from .interval_pruning import IntervalDispatch, plain_name
from .loop_summary import integer, plain

MIN_INT, MAX_INT = -(1 << 31), (1 << 31) - 1
COMPARE = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge}
REVERSE = {"<": ">", "<=": ">=", ">": "<", ">=": "<=", "==": "=="}


def scenario_bounds(scenario, name):
    bounds = (MIN_INT, MAX_INT)
    pending = [parse_expression(scenario.testing_condition)]
    while pending:
        node = pending.pop()
        if not isinstance(node, tree.BinaryOperation) or not plain(node):
            continue
        if node.operator == "&&":
            pending.extend((node.operandl, node.operandr))
        elif node.operator in REVERSE:
            lhs, rhs, op = node.operandl, node.operandr, node.operator
            if plain_name(rhs) == name:
                lhs, rhs, op = rhs, lhs, REVERSE[op]
            threshold = integer(rhs)
            if plain_name(lhs) == name and threshold is not None:
                bounds = IntervalDispatch.restrict(bounds, op, threshold)
    return bounds


def prefix_pieces(loop, anchor):
    shift = int(loop.ascending)
    cuts = {anchor + 1, MAX_INT + 1}
    for _, _, tests in loop.effects:
        for op, k, _ in tests:
            if op not in COMPARE:
                return None
            cut = k + shift + int(op in {"<=", ">"})
            if anchor < cut <= MAX_INT:
                cuts.add(cut)
    if len(cuts) > 14:
        return None
    pieces = [(MIN_INT, anchor, 0, 0)]
    offset = 0
    points = sorted(cuts)
    for first, stop in zip(points, points[1:]):
        i = first - shift
        rate = sum(
            amount
            for _, amount, tests in loop.effects
            if all(COMPARE[op](i, k) == selected for op, k, selected in tests)
        )
        intercept = offset - rate * (first - 1)
        pieces.append((first, stop - 1, cast_value("int", rate), cast_value("int", intercept)))
        offset += rate * (stop - first)
    return pieces


def tiered_expression(loop, start, end, base, scenario):
    anchor, variable = (start, end) if loop.ascending else (end, start)
    if type(anchor) is not int or not isinstance(variable, str):
        return None
    pieces = prefix_pieces(loop, anchor)
    if pieces is None:
        return None
    low, high = scenario_bounds(scenario, variable)
    if high < low:
        return None
    applicable = {(rate, bias) for a, b, rate, bias in pieces if a <= high and low <= b}
    if len(applicable) != 1:
        return None
    rate, bias = applicable.pop()
    terms = []
    if isinstance(base, str):
        terms.append(base)
    else:
        bias = cast_value("int", bias + base)
    if rate:
        terms.append(variable if rate == 1 else f"({rate} * {variable})")
    if bias or not terms:
        terms.append(str(bias))
    expr = " + ".join(terms)
    evidence = {
        "method": "constant per-index increments on an integer threshold partition",
        "result": "equivalent_on_scenario",
        "input": variable,
        "bounds_from_T": [low, high],
        "anchor": anchor,
        "ascending": loop.ascending,
        "prefix_pieces": pieces,
        "expression": expr,
    }
    return expr, evidence

from copy import copy

from javalang import tree

from .expression import parse_expression
from .immutable_loop import necessary_conjuncts, pure_syntax
from .interval_pruning import INVERSE, IntervalDispatch
from .java_frontend import expression_source
from .loop_summary import integer, member, plain, statements, update


def scalar_comparison(dispatch, term):
    prefix = getattr(term, "prefix_operators", None) or []
    if not prefix:
        return dispatch.comparison(term)
    if not isinstance(term, tree.BinaryOperation) or any(op != "!" for op in prefix):
        return None
    unwrapped = copy(term)
    unwrapped.prefix_operators = []
    comparison = dispatch.comparison(unwrapped)
    if comparison:
        name, op, literal = comparison
        return name, INVERSE[op] if len(prefix) % 2 else op, literal


def integer_extrema(node):
    if (
        isinstance(node, tree.MemberReference)
        and node.qualifier == "Integer"
        and plain(node)
        and node.member in {"MIN_VALUE", "MAX_VALUE"}
    ):
        return tree.Literal(value="0x80000000" if node.member == "MIN_VALUE" else "2147483647")
    if isinstance(node, tree.BinaryOperation):
        result = copy(node)
        result.operandl = integer_extrema(node.operandl)
        result.operandr = integer_extrema(node.operandr)
        return result
    return node


def int_local(stmt):
    if (
        not isinstance(stmt, tree.VariableDeclaration)
        or not isinstance(stmt.type, tree.BasicType)
        or stmt.type.name != "int"
        or stmt.type.dimensions
        or len(stmt.declarators) != 1
    ):
        return None
    d = stmt.declarators[0]
    if not d.dimensions:
        return d


def single_loop(stmt, acc, params, initial):
    block = statements(stmt)
    if len(block) != 1 or not isinstance(block[0], tree.ForStatement):
        return None
    loop = block[0]
    if not isinstance(loop.control, tree.ForControl):
        return None
    c = loop.control
    start = int_local(c.init)
    if (
        start is None
        or integer(start.initializer) != 0
        or len(c.update or []) != 1
        or update(c.update[0]) != (start.name, 1)
        or start.name in params
        or start.name == acc
    ):
        return None
    test = c.condition
    if (
        not isinstance(test, tree.BinaryOperation)
        or not plain(test)
        or test.operator != "<"
        or member(test.operandl) != start.name
    ):
        return None
    bound = test.operandr
    if (
        not isinstance(bound, tree.MemberReference)
        or bound.qualifier
        or bound.selectors
        or bound.postfix_operators
        or bound.member not in params
        or (bound.prefix_operators or []) not in ([], ["-"])
    ):
        return None
    body = statements(loop.body)
    if len(body) != 1 or not isinstance(body[0], tree.StatementExpression):
        return None
    op = body[0].expression
    if not isinstance(op, tree.Assignment) or member(op.expressionl) != acc:
        return None
    term, kind = op.value, op.type
    if (
        kind == "="
        and isinstance(term, tree.BinaryOperation)
        and plain(term)
        and member(term.operandl) == acc
    ):
        term, kind = term.operandr, term.operator + "="
    rate = member(term)
    if rate in params and kind == "*=" and initial == 0:
        return bound.member, bool(bound.prefix_operators), None, False
    if rate not in params or kind not in ("+=", "-="):
        return None
    return bound.member, bool(bound.prefix_operators), rate, kind == "-="


def contribution(plan, box):
    limit, negated, rate, subtract = plan
    if rate is None:
        return "0"
    lo, hi = box[limit]
    if negated:
        if lo >= 0 or hi == -(1 << 31):
            return "0"
        active = hi <= 0 and lo > -(1 << 31)
        positive = f"(-{limit}) > 0"
    else:
        if hi <= 0:
            return "0"
        active = lo >= 0
        positive = f"{limit} > 0"
    product = f"({rate} * {limit})"
    if negated != subtract:
        product = "-" + product
    return product if active else f"(({positive}) ? {product} : 0)"


def repeated_addition(program, spec, scenario, ids):
    body = program.method.body or []
    if (
        len(body) != 3
        or not isinstance(body[2], tree.ReturnStatement)
        or program.return_type != "int"
        or not program.parameters
        or program.parameters != {k: v.type for k, v in spec.inputs.items()}
        or set(program.parameters.values()) != {"int"}
    ):
        return None
    decl = int_local(body[0])
    if decl is None or member(body[2].expression) != decl.name or decl.name in program.parameters:
        return None
    initial = integer(decl.initializer)
    if initial is None:
        initial = member(decl.initializer)
        if initial not in program.parameters:
            return None
    stmt = body[1]
    condition = None
    if isinstance(stmt, tree.IfStatement) and stmt.else_statement is not None:
        branches = [
            single_loop(s, decl.name, program.parameters, initial)
            for s in (stmt.then_statement, stmt.else_statement)
        ]
        condition = stmt.condition
    else:
        branches = [single_loop(stmt, decl.name, program.parameters, initial)]
    if any(branch is None for branch in branches):
        return None
    dispatch = IntervalDispatch(program, spec, set())
    testing = parse_expression(scenario.testing_condition)
    if (
        "Integer." in scenario.testing_condition
        and program.class_name != "Integer"
        and "Integer" not in program.parameters
        and not program.tree.imports
        and not program.tree.package
        and len(program.tree.types) == 1
        and all(isinstance(m, tree.MethodDeclaration) for m in program.class_decl.body)
    ):
        testing = integer_extrema(testing)
    if not pure_syntax(testing):
        return None
    box = dict(dispatch.bounds)
    for term in necessary_conjuncts(testing):
        cmp = scalar_comparison(dispatch, term)
        if cmp:
            name, op, value = cmp
            box[name] = dispatch.restrict(box[name], op, value)
    if any(low > high for low, high in box.values()):
        return None
    if condition is None:
        delta = contribution(branches[0], box)
    else:
        cmp = scalar_comparison(dispatch, condition)
        if not cmp:
            return None
        name, op, value = cmp
        alternatives = []
        for plan, predicate in zip(branches, (op, INVERSE[op])):
            bounds = dispatch.restrict(box[name], predicate, value)
            alternatives.append(
                contribution(plan, {**box, name: bounds}) if bounds[0] <= bounds[1] else None
            )
        yes, no = alternatives
        delta = (
            no
            if yes is None
            else yes
            if no is None or yes == no
            else f"({expression_source(condition)} ? {yes} : {no})"
        )
    value = str(initial) if delta == "0" else delta if initial == 0 else f"({initial} + ({delta}))"
    result = tree.ReturnStatement(expression=parse_expression(value))
    origins = {id(node) for stmt in body for _, node in stmt if id(node) in ids}
    return (
        [result],
        {id(result): origins},
        dict(
            kind=(
                "zero_product_return"
                if all(p[2] is None for p in branches)
                else "invariant_addend_return"
            ),
            expression=value,
            bounds=box,
            result="equivalent_on_scenario",
            evidence="Strict unit-stride int loop from zero with an invariant operand. Additive updates commute modulo 2^32, and multiplication preserves a zero accumulator.",
        ),
    )

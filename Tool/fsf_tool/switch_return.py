from javalang import tree

from .decision_tree import GuardSpace, OutsideFragment
from .errors import FSFToolError
from .expression import INTEGER_TYPES, parse_expression
from .interval_pruning import integer_literal, plain_name
from .java_frontend import switch_suffix


def possible_values(expr, selector):
    if not isinstance(expr, tree.BinaryOperation) or getattr(expr, "prefix_operators", None):
        return None
    if expr.operator == "==":
        for a, b in ((expr.operandl, expr.operandr), (expr.operandr, expr.operandl)):
            if plain_name(a) == selector:
                value = integer_literal(b)
                if value is not None:
                    return {value}
    if expr.operator in {"&&", "||"}:
        a = possible_values(expr.operandl, selector)
        b = possible_values(expr.operandr, selector)
        if expr.operator == "&&":
            if a is None:
                return b
            return a if b is None else a & b
        return None if a is None or b is None else a | b
    return None


def finite_switch_return(program, scenario):
    body = program.method.body or []
    temp = temp_type = final = None
    if len(body) == 1 and isinstance(body[0], tree.SwitchStatement):
        switch = body[0]
    elif (
        len(body) == 3
        and isinstance(body[0], tree.LocalVariableDeclaration)
        and isinstance(body[1], tree.SwitchStatement)
        and isinstance(body[2], tree.ReturnStatement)
    ):
        decl, switch, final = body
        if (
            len(decl.declarators) != 1
            or decl.declarators[0].initializer is not None
            or decl.type.name not in INTEGER_TYPES
            or decl.declarators[0].dimensions
            or decl.type.dimensions
        ):
            return None
        temp, temp_type = decl.declarators[0].name, decl.type.name
        if plain_name(final.expression) != temp:
            return None
    else:
        return None
    selector = plain_name(switch.expression)
    if selector not in program.parameters or program.return_type not in INTEGER_TYPES:
        return None
    testing = parse_expression(scenario.testing_condition)
    values = possible_values(testing, selector)
    if not values or len(values) < 2 or len(values) > 8:
        return None
    by_value = {}
    default = None
    for index, case in enumerate(switch.cases):
        if not case.case:
            default = index
        for label in case.case or []:
            value = integer_literal(label)
            if value is None:
                return None
            by_value[value] = index
    groups = {}
    for value in sorted(values):
        entry = by_value.get(value, default)
        if entry is None:
            return None
        groups.setdefault(entry, []).append(value)
    if len(groups) == len(switch.cases):
        return None
    origins = set()
    if len(groups) > 1:
        origins.add(id(switch))
    arms = []
    space = GuardSpace(program.parameters)
    zero_divisors = []
    for index, labels in groups.items():
        suffix = switch_suffix(switch, index)
        if suffix is None or len(suffix) != 1:
            return None
        stmt = suffix[0]
        if isinstance(stmt, tree.ReturnStatement):
            rhs = stmt.expression
        elif isinstance(stmt, tree.StatementExpression) and temp is not None:
            expr = stmt.expression
            if (
                not isinstance(expr, tree.Assignment)
                or expr.type != "="
                or plain_name(expr.expressionl) != temp
            ):
                return None
            rhs = expr.value
        else:
            return None
        try:
            space.integer(rhs)
        except (OutsideFragment, FSFToolError, ValueError):
            return None
        if isinstance(rhs, tree.BinaryOperation) and rhs.operator in {"/", "%"}:
            divisor = rhs.operandr
            name = plain_name(divisor)
            if integer_literal(divisor) == 0 or (
                name is not None and possible_values(testing, name) == {0}
            ):
                zero_divisors.append(name or "0")
        if isinstance(stmt, tree.StatementExpression):
            if temp_type != program.return_type:
                rhs = tree.Cast(type=tree.BasicType(name=temp_type), expression=rhs)
            origins.add(id(final))
        lhs = tree.Cast(type=tree.BasicType(name=program.return_type), expression=rhs)
        origins.add(id(stmt))
        arms.append((labels, lhs))
    expr = arms[-1][1]
    same_exception = len(zero_divisors) == len(arms)
    if same_exception:
        origins.discard(id(switch))
    for labels, rhs in reversed([] if same_exception else arms[:-1]):
        test = None
        for value in labels:
            equal = tree.BinaryOperation(
                operator="==", operandl=switch.expression, operandr=tree.Literal(value=str(value) + "L")
            )
            test = (
                equal
                if test is None
                else tree.BinaryOperation(operator="||", operandl=test, operandr=equal)
            )
        expr = tree.TernaryExpression(condition=test, if_true=rhs, if_false=expr)
    stmt = tree.ReturnStatement(expression=expr)
    proof = {
        "kind": "SwitchStatement",
        "method": "finite selector projection",
        "line": switch.position.line,
        "selector": selector,
        "groups": groups,
        "result": "equivalent_on_scenario",
    }
    if same_exception:
        proof["zero_divisors"] = zero_divisors
    return [stmt], {id(stmt): origins}, proof

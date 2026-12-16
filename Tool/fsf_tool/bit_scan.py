from javalang import tree

from .expression import parse_expression
from .immutable_loop import necessary_conjuncts, pure_syntax
from .loop_summary import integer, member, plain, statements, update
from .repeated_addition import int_local


def low_bit(node):
    if isinstance(node, tree.BinaryOperation) and plain(node) and node.operator == "&":
        if integer(node.operandr) == 1:
            return member(node.operandl)
        if integer(node.operandl) == 1:
            return member(node.operandr)


def shift(stmt):
    if not isinstance(stmt, tree.StatementExpression) or not isinstance(
        stmt.expression, tree.Assignment
    ):
        return None
    expr = stmt.expression
    dest = member(expr.expressionl)
    if expr.type == ">>>=" and integer(expr.value) == 1:
        return dest
    rhs = expr.value
    if (
        expr.type == "="
        and isinstance(rhs, tree.BinaryOperation)
        and plain(rhs)
        and rhs.operator == ">>>"
        and member(rhs.operandl) == dest
        and integer(rhs.operandr) == 1
    ):
        return dest


def until_zero(node):
    if not isinstance(node, tree.BinaryOperation) or not plain(node):
        return None
    if node.operator == "!=" and integer(node.operandr) == 0:
        name = member(node.operandl)
        return (name,) if name else None
    if node.operator == "||":
        a, b = until_zero(node.operandl), until_zero(node.operandr)
        if a and b:
            return a + b


def known_xor_count(testing, a, b):
    if pure_syntax(testing):
        for term in necessary_conjuncts(testing):
            if not isinstance(term, tree.BinaryOperation) or not plain(term) or term.operator != "==":
                continue
            for lhs, rhs in ((term.operandl, term.operandr), (term.operandr, term.operandl)):
                if member(lhs) not in (a, b) or not isinstance(rhs, tree.MemberReference):
                    continue
                if (
                    {member(lhs), rhs.member} != {a, b}
                    or rhs.qualifier
                    or rhs.postfix_operators
                    or rhs.selectors
                ):
                    continue
                if not rhs.prefix_operators:
                    return 0
                if rhs.prefix_operators == ["~"]:
                    return 32


def bit_scan(program, spec, scenario, ids):
    body = program.method.body or []
    if (
        len(body) != 3
        or not isinstance(body[1], tree.WhileStatement)
        or not isinstance(body[2], tree.ReturnStatement)
        or program.return_type != "int"
        or set(program.parameters.values()) != {"int"}
        or program.parameters != {k: v.type for k, v in spec.inputs.items()}
        or "java" in program.parameters
        or program.class_name == "java"
        or program.tree.imports
        or program.tree.package
        or len(program.tree.types) != 1
        or any(not isinstance(m, tree.MethodDeclaration) for m in program.class_decl.body)
    ):
        return None
    acc = int_local(body[0])
    if (
        acc is None
        or integer(acc.initializer) != 0
        or member(body[2].expression) != acc.name
        or acc.name in program.parameters
    ):
        return None
    names = until_zero(body[1].condition)
    if (
        not names
        or len(names) not in (1, 2)
        or len(set(names)) != len(names)
        or not set(names) <= set(program.parameters)
    ):
        return None
    items = statements(body[1].body)
    if (
        len(items) != 1 + len(names)
        or not isinstance(items[0], tree.IfStatement)
        or items[0].else_statement is not None
        or {shift(stmt) for stmt in items[1:]} != set(names)
    ):
        return None
    yes = statements(items[0].then_statement)
    if (
        len(yes) != 1
        or not isinstance(yes[0], tree.StatementExpression)
        or update(yes[0].expression) != (acc.name, 1)
    ):
        return None
    guard = items[0].condition
    if not isinstance(guard, tree.BinaryOperation) or not plain(guard):
        return None
    value = None
    if (
        len(names) == 2
        and guard.operator == "!="
        and {low_bit(guard.operandl), low_bit(guard.operandr)} == set(names)
    ):
        value = known_xor_count(parse_expression(scenario.testing_condition), *names)
        operand = f"({names[0]} ^ {names[1]})"
    elif (
        len(names) == 1
        and low_bit(guard.operandl) == names[0]
        and (guard.operator, integer(guard.operandr)) in (("!=", 0), ("==", 1))
    ):
        operand = names[0]
    else:
        return None
    expr = f"java.lang.Integer.bitCount({operand})" if value is None else str(value)
    ret = tree.ReturnStatement(expression=parse_expression(expr))
    orig = {id(z) for stmt in body for _, z in stmt if id(z) in ids}
    return (
        [ret],
        {id(ret): orig},
        dict(
            kind="unsigned_bit_scan",
            expression=expr,
            result="equivalent_on_scenario",
            evidence="Unsigned unit shifts inspect the low bit of each input until all remaining bits are zero; missing trailing high bits contribute zero.",
        ),
    )

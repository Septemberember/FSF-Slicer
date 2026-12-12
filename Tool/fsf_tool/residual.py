from copy import copy

from javalang import tree

from .expression import type_to_string


def _plain_name(node):
    if (
        isinstance(node, tree.MemberReference)
        and not node.qualifier
        and not node.selectors
        and not node.prefix_operators
        and not node.postfix_operators
    ):
        return node.member
    return None


def _definition(node):
    if isinstance(node, tree.LocalVariableDeclaration) and len(node.declarators) == 1:
        decl = node.declarators[0]
        if not decl.dimensions and decl.initializer is not None:
            return decl.name, decl.initializer
    if isinstance(node, tree.StatementExpression):
        expr = node.expression
        if isinstance(expr, tree.Assignment) and expr.type == "=":
            name = _plain_name(expr.expressionl)
            if name is not None:
                return name, expr.value
    return None


def _direct_read(node):
    while isinstance(node, tree.Cast):
        if (
            getattr(node, "prefix_operators", None)
            or getattr(node, "postfix_operators", None)
            or getattr(node, "selectors", None)
            or not isinstance(node.type, tree.BasicType)
            or node.type.dimensions
        ):
            return None
        node = node.expression
    return _plain_name(node)


def _replace_read(node, value):
    if isinstance(node, tree.Cast):
        result = copy(node)
        result.expression = _replace_read(node.expression, value)
        return result
    return value


def forward_return_temporaries(nodes, program):
    if len(nodes) < 2 or not isinstance(nodes[-1], tree.ReturnStatement):
        return nodes, {}
    name = _direct_read(nodes[-1].expression)
    if name is None or not _definition(nodes[-2]):
        return nodes, {}
    types = {
        d.name: type_to_string(decl.type)
        for _, decl in program.method
        if isinstance(decl, tree.VariableDeclaration)
        and isinstance(decl.type, tree.BasicType)
        and not decl.type.dimensions
        for d in decl.declarators
        if not d.dimensions
    }
    expression = nodes[-1].expression
    tail = len(nodes) - 1
    provenance = {id(nodes[-1])}
    while tail and name in types:
        item = _definition(nodes[tail - 1])
        if item is None or item[0] != name:
            break
        value = tree.Cast(type=tree.BasicType(name=types[name]), expression=item[1])
        expression = _replace_read(expression, value)
        provenance.add(id(nodes[tail - 1]))
        tail -= 1
        name = _direct_read(expression)
    if tail == len(nodes) - 1:
        return nodes, {}
    result = copy(nodes[-1])
    result.expression = expression
    return [*nodes[:tail], result], {id(result): provenance}


def dead_conditional_writes(statement, scalar_names):
    safe_nodes = (
        tree.IfStatement,
        tree.BlockStatement,
        tree.StatementExpression,
        tree.LocalVariableDeclaration,
        tree.VariableDeclarator,
        tree.BasicType,
        tree.Assignment,
        tree.Literal,
        tree.MemberReference,
        tree.BinaryOperation,
        tree.Cast,
        tree.TernaryExpression,
    )
    writes = set()
    for _, node in statement:
        if not isinstance(node, safe_nodes):
            return None
        if isinstance(node, tree.VariableDeclarator):
            if node.dimensions or node.name not in scalar_names:
                return None
            writes.add(node.name)
        elif isinstance(node, tree.Assignment):
            name = _plain_name(node.expressionl)
            if name not in scalar_names or node.type in {"/=", "%="}:
                return None
            writes.add(name)
        elif isinstance(node, tree.MemberReference):
            if node.qualifier or node.selectors or node.member not in scalar_names:
                return None
        elif isinstance(node, tree.BinaryOperation) and node.operator in {"/", "%"}:
            return None
        if getattr(node, "postfix_operators", None) or set(
            getattr(node, "prefix_operators", None) or ()
        ) - {"!", "~", "+", "-"}:
            return None
        if getattr(node, "selectors", None):
            return None
    return writes

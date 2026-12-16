from javalang import tree

from .decision_tree import ALL, GuardSpace, OutsideFragment
from .errors import FSFToolError
from .expression import collect_uses, parse_expression
from .java_parser import walk_nodes
from .interval_pruning import singleton_inputs
from .scalar_residual import IntFacts


LOOPS = (tree.WhileStatement, tree.DoStatement, tree.ForStatement)


def necessary_conjuncts(root):
    stack = [root]
    while stack:
        term = stack.pop()
        if (
            isinstance(term, tree.BinaryOperation)
            and term.operator == "&&"
            and not getattr(term, "prefix_operators", None)
        ):
            stack.extend((term.operandr, term.operandl))
        else:
            yield term


def pure_syntax(expr):
    permitted = (tree.BinaryOperation, tree.Literal, tree.MemberReference)
    return all(
        isinstance(n, permitted)
        and not getattr(n, "selectors", None)
        and not getattr(n, "postfix_operators", None)
        and not set(getattr(n, "prefix_operators", None) or ()) - {"!", "~", "-", "+"}
        and not getattr(n, "qualifier", None)
        for n in walk_nodes(expr)
    )


def immutable_outer_guards(program, spec, nodes, modified, scenario):
    outer, inner = [], []
    for node in nodes.values():
        if isinstance(node.ast, tree.IfStatement):
            inside_loop = any(isinstance(nodes[parent].ast, LOOPS) for parent in node.control_parents)
            (inner if inside_loop else outer).append(node)
    nested = any(
        isinstance(n.ast, LOOPS) and any(isinstance(nodes[p].ast, LOOPS) for p in n.control_parents)
        for n in nodes.values()
    )
    if not outer:
        return ({}, []) if nested else None
    params = program.parameters
    immutable = params.keys() - modified
    if not nested and any(node.uses & immutable and node.uses - immutable for node in inner):
        return None
    eligible = [
        (node.ast, node.uses)
        for node in outer
        if node.uses and node.uses <= immutable and pure_syntax(node.ast.condition)
    ]
    if nested and not eligible and outer and outer[0].ast is program.method.body[0]:
        first = outer[0]
        if first.uses and first.uses <= params.keys() and pure_syntax(first.ast.condition):
            eligible = [(first.ast, first.uses)]
    if not eligible:
        return None
    testing = parse_expression(scenario.testing_condition)
    if singleton_inputs(spec, testing) is not None or not pure_syntax(testing):
        return None
    terms = [(t, collect_uses(t)) for t in necessary_conjuncts(testing)]
    decisions, evidence = {}, []
    for statement, uses in eligible:
        space = IntFacts(params) if set(params.values()) <= {"int"} else GuardSpace(params)
        try:
            condition, guard_defined = space.boolean(statement.condition)
        except (OutsideFragment, FSFToolError, ValueError):
            continue
        active = ALL
        for term, names in terms:
            if names.isdisjoint(uses):
                continue
            try:
                truth, defined = space.boolean(term)
                active &= truth & defined
            except (OutsideFragment, FSFToolError, ValueError):
                continue
        active &= getattr(space, "valid", ALL)
        if not active or active & ~guard_defined:
            continue
        take = active & condition
        if take not in (0, active):
            continue
        selected = bool(take)
        decisions[id(statement)] = selected
        evidence.append(
            dict(
                kind="IfStatement",
                line=statement.position.line,
                selected=selected,
                method="immutable outer guard implication",
                result="unsat",
                predicates=[list(key) for key in space.atoms],
                active=hex(active),
                guard=hex(condition),
                defined=hex(guard_defined),
            )
        )
    return (decisions, evidence) if decisions or nested else None

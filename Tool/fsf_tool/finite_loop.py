from javalang import tree

from .errors import FSFToolError
from .executor import ConcolicExecutor
from .expression import ExpressionEngine, INTEGER_TYPES, parse_expression, type_to_string
from .interval_pruning import singleton_inputs
from .models import TYPE_LIMITS
from .java_parser import walk_nodes


class ConcreteLoop(ConcolicExecutor):
    site = None

    def _sum_loop(self, node, state):
        return False

    def _evaluate(self, expression, state):
        engine = ExpressionEngine(state.variable_types, choose=bool)
        value = engine.evaluate(expression, state.concrete_env)
        return value, value

    def _statement(self, node, state):
        if isinstance(node, tree.ReturnStatement):
            self.site = node
        super()._statement(node, state)


ALLOWED = (
    tree.BlockStatement,
    tree.IfStatement,
    tree.ForStatement,
    tree.ForControl,
    tree.WhileStatement,
    tree.DoStatement,
    tree.SwitchStatement,
    tree.SwitchStatementCase,
    tree.BreakStatement,
    tree.ContinueStatement,
    tree.ReturnStatement,
    tree.LocalVariableDeclaration,
    tree.VariableDeclaration,
    tree.VariableDeclarator,
    tree.StatementExpression,
    tree.Assignment,
    tree.BasicType,
    tree.BinaryOperation,
    tree.MemberReference,
    tree.Literal,
    tree.TernaryExpression,
    tree.Cast,
)


def pure_body(program):
    types = dict(program.parameters)
    refs, ternaries = set(), []
    loop = False
    literals = ExpressionEngine({})
    for node in walk_nodes(program.method.body):
        if (
            not isinstance(node, ALLOWED)
            or getattr(node, "selectors", None)
            or getattr(node, "label", None)
            or getattr(node, "goto", None)
        ):
            return False
        if isinstance(node, (tree.WhileStatement, tree.DoStatement, tree.ForStatement)):
            loop = True
        elif isinstance(node, tree.VariableDeclaration):
            kind = type_to_string(node.type)
            for decl in node.declarators:
                if decl.dimensions or decl.name in types:
                    return False
                types[decl.name] = kind
        elif isinstance(node, tree.BasicType):
            if node.dimensions or node.name not in INTEGER_TYPES | {"boolean"}:
                return False
        elif isinstance(node, tree.MemberReference):
            if node.qualifier:
                return False
            refs.add(node.member)
        elif isinstance(node, tree.Literal):
            if literals.kind(node) not in INTEGER_TYPES | {"boolean"}:
                return False
        elif isinstance(node, tree.TernaryExpression):
            ternaries.append(node)
    if not loop or not refs <= types.keys():
        return False
    engine = ExpressionEngine(types)
    return all(
        engine.kind(arm) in {"int", "long", "boolean"}
        for node in ternaries
        for arm in (node.if_true, node.if_false)
    )


def bounded_loop_return(program, spec, scenario, node_ids):
    testing = parse_expression(scenario.testing_condition)
    inputs = singleton_inputs(spec, testing)
    if inputs is None or program.return_type not in INTEGER_TYPES | {"boolean"}:
        return None
    if program.parameters != {k: v.type for k, v in spec.inputs.items()}:
        return None
    if any(
        not TYPE_LIMITS[spec.inputs[name].type][0] <= value <= TYPE_LIMITS[spec.inputs[name].type][1]
        for name, value in inputs.items()
    ):
        return None
    if any(
        isinstance(n, (tree.Assignment, tree.MethodInvocation, tree.ClassCreator))
        or set(
            (getattr(n, "prefix_operators", None) or []) + (getattr(n, "postfix_operators", None) or [])
        )
        & {"++", "--"}
        for n in walk_nodes(testing)
    ):
        return None
    try:
        if not pure_body(program):
            return None
    except (FSFToolError, ValueError, ArithmeticError):
        return None

    executor = ConcreteLoop(program, spec, inputs)
    state = executor.execute(inputs)
    if state.truncated or state.exception or executor.site is None:
        return None
    value = state.concrete_outputs.get("return_value")
    if type(value) not in {int, bool}:
        return None
    if type(value) is bool:
        literal = tree.Literal(value=str(value).lower())
    else:
        suffix = "L" if program.return_type == "long" else ""
        literal = tree.Literal(
            value=str(abs(value)) + suffix, prefix_operators=["-"] if value < 0 else []
        )
    stmt = tree.ReturnStatement(expression=literal)
    proof = {
        "kind": "ConstantReturn",
        "method": "singleton integer input and completed execution",
        "input": inputs,
        "loop_iterations": state.loop_iterations,
        "return_node": node_ids[id(executor.site)],
        "selected": value,
        "result": "constant_on_scenario",
    }
    return [stmt], {id(stmt): {id(executor.site)}}, proof

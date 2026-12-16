from dataclasses import dataclass

from javalang import tree
import z3
from .loop_summary import member, plain, statements, update
from .expression import cast_value


@dataclass(frozen=True)
class InvariantUpdate:
    index: str
    bound: str
    negate_bound: bool
    accumulator: str
    operand: str
    operator: str


def plan(node):
    if not isinstance(node, tree.ForStatement) or not isinstance(node.control, tree.ForControl):
        return None
    control = node.control
    test = control.condition
    body = statements(node.body)
    if (
        not isinstance(test, tree.BinaryOperation)
        or not plain(test)
        or test.operator != "<"
        or len(control.update or []) != 1
        or len(body) != 1
        or not isinstance(body[0], tree.StatementExpression)
    ):
        return None
    idx = member(test.operandl)
    limit = test.operandr
    if (
        not idx
        or update(control.update[0]) != (idx, 1)
        or not isinstance(limit, tree.MemberReference)
        or limit.qualifier
        or limit.selectors
        or limit.postfix_operators
        or (limit.prefix_operators or []) not in ([], ["-"])
    ):
        return None
    stmt = body[0].expression
    if not isinstance(stmt, tree.Assignment):
        return None
    dest, term, op = member(stmt.expressionl), stmt.value, stmt.type
    if (
        op == "="
        and isinstance(term, tree.BinaryOperation)
        and plain(term)
        and member(term.operandl) == dest
    ):
        term, op = term.operandr, term.operator + "="
    rate = member(term)
    if (
        not dest
        or not rate
        or op not in ("+=", "-=", "*=")
        or idx == dest
        or {dest, idx} & {limit.member, rate}
    ):
        return None
    return InvariantUpdate(idx, limit.member, bool(limit.prefix_operators), dest, rate, op)


def apply(plan, state, record, clock):
    idx, bound = plan.index, plan.bound
    dest, rate = plan.accumulator, plan.operand
    if any(
        state.variable_types.get(x) != "int" or x not in state.symbolic_env
        for x in (idx, bound, dest, rate)
    ):
        return False

    if plan.operator == "*=":
        initial = state.symbolic_env[dest]
        proved_zero = (type(initial) is int and initial == 0) or (
            z3.is_bv_value(initial) and initial.as_long() == 0
        )
        if not proved_zero or state.concrete_env[dest] != 0:
            return False

    def limits(env):
        stop = env[bound]
        return env[idx], cast_value("int", -stop) if plan.negate_bound else stop

    def advance(env, low, high):
        if plan.operator != "*=":
            amount = (high - low) * env[rate]
            env[dest] = cast_value(
                "int", env[dest] - amount if plan.operator == "-=" else env[dest] + amount
            )
        env[idx] = high

    low, high = limits(state.concrete_env)
    entered = low < high
    start = clock()
    a, b = limits(state.symbolic_env)
    record(a < b, entered, state)
    if entered:
        advance(state.symbolic_env, a, b)
    state.symbolic_ns += clock() - start
    if entered:
        advance(state.concrete_env, low, high)
    state.summarized_loops += 1
    state.trace.append(f"exact invariant {plan.operator} loop summary: {max(0, high - low)} iterations")
    return True

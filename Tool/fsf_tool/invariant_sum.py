from javalang import tree
from .loop_summary import member, plain, statements, update
from .expression import cast_value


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
        or op not in ("+=", "-=")
        or idx == dest
        or {dest, idx} & {limit.member, rate}
    ):
        return None
    return idx, limit.member, bool(limit.prefix_operators), dest, rate, op == "-="


def apply(plan, state, record, clock):
    idx, bound, negate, dest, rate, subtract = plan
    if any(
        state.variable_types.get(x) != "int" or x not in state.symbolic_env
        for x in (idx, bound, dest, rate)
    ):
        return False

    def limits(env):
        stop = env[bound]
        return env[idx], cast_value("int", -stop) if negate else stop

    def advance(env, low, high):
        amount = (high - low) * env[rate]
        env[dest] = cast_value("int", env[dest] - amount if subtract else env[dest] + amount)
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
    state.trace.append(f"exact invariant-addend summary: {max(0, high - low)} iterations")
    return True

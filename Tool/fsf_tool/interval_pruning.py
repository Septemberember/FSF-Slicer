from javalang import tree

from .expression import ExpressionEngine, INTEGER_TYPES, cast_value, effective_bounds, parse_expression
from .java_frontend import switch_suffix


REVERSE = {"<": ">", "<=": ">=", ">": "<", ">=": "<=", "==": "==", "!=": "!="}
INVERSE = {"<": ">=", "<=": ">", ">": "<=", ">=": "<", "==": "!=", "!=": "=="}


def plain_name(expr):
    if isinstance(expr, tree.MemberReference) and not (
        expr.qualifier or expr.selectors or expr.prefix_operators or expr.postfix_operators
    ):
        return expr.member
    return None


def integer_literal(expr):
    if not isinstance(expr, tree.Literal) or expr.selectors or expr.postfix_operators:
        return None
    try:
        engine = ExpressionEngine({})
        if engine.kind(expr) in INTEGER_TYPES:
            return engine.evaluate(expr, {})
    except Exception:
        pass
    return None


class IntervalDispatch:
    def __init__(self, program, spec, modified):
        self.body = program.method.body or []
        self.bounds = {
            name: effective_bounds(var, spec.config)
            for name, var in spec.inputs.items()
            if var.type in INTEGER_TYPES and name not in modified
        }

    def comparison(self, node):
        if not isinstance(node, tree.BinaryOperation) or getattr(node, "prefix_operators", None):
            return None
        op = node.operator
        if op not in REVERSE:
            return None
        ref, literal = node.operandl, node.operandr
        if isinstance(ref, tree.Literal):
            ref, literal, op = literal, ref, REVERSE[op]
        if plain_name(ref) not in self.bounds:
            return None
        value = integer_literal(literal)
        if value is None:
            return None
        return ref.member, op, value

    @staticmethod
    def restrict(bounds, op, value):
        low, high = bounds
        if op == "<":
            high = min(high, value - 1)
        elif op == "<=":
            high = min(high, value)
        elif op == ">":
            low = max(low, value + 1)
        elif op == ">=":
            low = max(low, value)
        elif op == "==":
            low, high = max(low, value), min(high, value)
        elif op == "!=":
            low += low == value
            high -= high == value
        return low, high

    def switch(self, stmt, bounds, excluded):
        name = plain_name(stmt.expression)
        if name not in bounds:
            return None
        low, high = bounds[name]
        remaining = high - low + 1 - sum(low <= n <= high for n in excluded.get(name, ()))
        entries = set()
        default = len(stmt.cases)
        for index, case in enumerate(stmt.cases):
            if not case.case:
                default = index
            for label in case.case or []:
                value = integer_literal(label)
                if value is None:
                    return None
                if low <= value <= high and value not in excluded.get(name, ()):
                    entries.add(index)
                    remaining -= 1
        if remaining > 0:
            entries.add(default)
        if len(entries) != 1:
            return None
        index = entries.pop()
        suffix = switch_suffix(stmt, index)
        if suffix is None:
            return None
        return (
            index,
            suffix,
            f"{name} in [{low},{high}] except {sorted(excluded.get(name, ()))} selects entry {index}",
        )

    def loop_entry(self, stmt, bounds):
        control = stmt.control if isinstance(stmt, tree.ForStatement) else None
        initial = dict(bounds)
        if control is not None:
            if not isinstance(control, tree.ForControl):
                return None
            if control.init:
                decl = control.init
                if not isinstance(decl, tree.VariableDeclaration) or decl.type.name not in INTEGER_TYPES:
                    return None
                for var in decl.declarators:
                    value = integer_literal(var.initializer)
                    if value is None:
                        return None
                    value = cast_value(decl.type.name, value)
                    initial[var.name] = value, value
            guard = control.condition
        else:
            guard = stmt.condition
        if (
            not isinstance(guard, tree.BinaryOperation)
            or guard.operator not in REVERSE
            or getattr(guard, "prefix_operators", None)
        ):
            return None
        operands = []
        for expr in (guard.operandl, guard.operandr):
            interval = initial.get(plain_name(expr))
            if interval is None:
                literal = integer_literal(expr)
                if literal is None:
                    return None
                interval = literal, literal
            operands.append(interval)
        (a, b), (c, d) = operands
        op = guard.operator
        if op in {">", ">="}:
            a, b, c, d = c, d, a, b
            op = REVERSE[op]
        if op == "<":
            take, skip = b < c, a >= d
        elif op == "<=":
            take, skip = b <= c, a > d
        else:
            same, disjoint = a == b == c == d, b < c or d < a
            take, skip = (same, disjoint) if op == "==" else (disjoint, same)
        if not (take or skip):
            return None
        return (
            take,
            f"entry operand ranges {operands[0]}, {operands[1]} force {guard.operator} to {take}",
        )

    def run(self, scenario):
        if not self.bounds:
            return None
        self.removable_loop_initializers = set()
        bounds = dict(self.bounds)
        exclusions = {}
        pending = [parse_expression(scenario.testing_condition)]
        while pending:
            term = pending.pop()
            if (
                isinstance(term, tree.BinaryOperation)
                and term.operator == "&&"
                and not getattr(term, "prefix_operators", None)
            ):
                pending.extend((term.operandl, term.operandr))
                continue
            atom = self.comparison(term)
            if atom is not None:
                name, op, value = atom
                bounds[name] = self.restrict(bounds[name], op, value)
                if op == "!=":
                    exclusions.setdefault(name, set()).add(value)
        if any(lo > hi for lo, hi in bounds.values()):
            return None
        decisions, proofs = {}, []
        pending = list(reversed(self.body))
        while pending:
            statement = pending.pop()
            if isinstance(statement, tree.BlockStatement):
                pending.extend(reversed(statement.statements))
            elif isinstance(statement, tree.IfStatement):
                atom = self.comparison(statement.condition)
                if atom is None:
                    return None
                name, op, value = atom
                lo, hi = bounds[name]
                for selected, excluded in ((True, INVERSE[op]), (False, op)):
                    lower, upper = self.restrict((lo, hi), excluded, value)
                    if lower > upper:
                        decisions[id(statement)] = selected
                        proofs.append(
                            {
                                "line": statement.position.line,
                                "kind": "IfStatement",
                                "selected": selected,
                                "method": "integer-interval intersection",
                                "obligation": f"{lo} <= {name} <= {hi} and {name} {excluded} {value}",
                                "result": "unsat",
                            }
                        )
                        successor = statement.then_statement if selected else statement.else_statement
                        if successor is not None:
                            pending.append(successor)
                        break
                else:
                    return None
            elif isinstance(statement, tree.SwitchStatement):
                entry = self.switch(statement, bounds, exclusions)
                if entry is None:
                    return None
                selected, suffix, obligation = entry
                decisions[id(statement)] = selected
                proofs.append(
                    {
                        "line": statement.position.line,
                        "kind": "SwitchStatement",
                        "selected": selected,
                        "method": "integer switch domain",
                        "obligation": obligation,
                        "result": "unsat",
                    }
                )
                pending.extend(reversed(suffix))
            elif isinstance(statement, (tree.ForStatement, tree.WhileStatement)):
                entry = self.loop_entry(statement, bounds)
                if entry is None:
                    return None
                take, obligation = entry
                if take:
                    if any(
                        isinstance(
                            n,
                            (
                                tree.IfStatement,
                                tree.SwitchStatement,
                                tree.WhileStatement,
                                tree.ForStatement,
                                tree.DoStatement,
                            ),
                        )
                        for _, n in statement.body
                    ):
                        return None
                else:
                    decisions[id(statement)] = False
                    if isinstance(statement, tree.ForStatement) and statement.control.init:
                        self.removable_loop_initializers.add(id(statement))
                    proofs.append(
                        {
                            "line": statement.position.line,
                            "kind": type(statement).__name__,
                            "selected": False,
                            "method": "integer loop entry",
                            "obligation": obligation,
                            "result": "unsat",
                        }
                    )
            elif isinstance(statement, (tree.ReturnStatement, tree.ThrowStatement)):
                break
            elif not isinstance(statement, (tree.LocalVariableDeclaration, tree.StatementExpression)):
                return None
        return decisions, proofs


def singleton_inputs(spec, testing):
    bounds = {}
    for name, variable in spec.inputs.items():
        if variable.type not in INTEGER_TYPES:
            return None
        bounds[name] = effective_bounds(variable, spec.config)
    terms = [testing]
    while terms:
        node = terms.pop()
        if not isinstance(node, tree.BinaryOperation) or getattr(node, "prefix_operators", None):
            continue
        if node.operator == "&&":
            terms.extend((node.operandl, node.operandr))
            continue
        if node.operator not in REVERSE:
            continue
        a, b, op = node.operandl, node.operandr, node.operator
        if isinstance(a, tree.Literal):
            a, b, op = b, a, REVERSE[op]
        name = plain_name(a)
        if name not in bounds:
            continue
        value = integer_literal(b)
        if value is not None:
            bounds[name] = IntervalDispatch.restrict(bounds[name], op, value)
    if any(lo != hi for lo, hi in bounds.values()):
        return None
    return {name: lo for name, (lo, hi) in bounds.items()}

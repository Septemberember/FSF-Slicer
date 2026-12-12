from copy import copy
import re

from javalang import tree

from .decision_tree import ALL, GuardSpace, OutsideFragment
from .errors import FSFToolError
from .expression import ExpressionEngine, parse_expression
from .java_frontend import expression_source


def bare(node):
    return not any(
        getattr(node, k, None) for k in ("selectors", "prefix_operators", "postfix_operators")
    )


def decimal(text):
    return int(text) if len(text) <= 12 and re.fullmatch(r"-?(?:0|[1-9][0-9]*)", text) else None


class IntFacts(GuardSpace):
    def __init__(self, types):
        super().__init__(types)
        self.groups = {}
        self.valid = ALL

    def integer(self, node):
        if isinstance(node, tree.Literal) and ExpressionEngine({}).kind(node) != "int":
            raise OutsideFragment
        if (
            isinstance(node, tree.MethodInvocation)
            and node.qualifier == "Math"
            and node.member == "abs"
            and len(node.arguments) == 1
            and bare(node)
        ):
            _, defined = self.integer(node.arguments[0])
            return expression_source(node), defined
        return super().integer(node)

    def atom(self, key):
        if key in self.atoms:
            return self.atoms[key]
        mask = super().atom(key)
        if len(key) != 3 or key[0] not in ("==", "<"):
            return mask
        op, a, b = key
        left, right = decimal(a), decimal(b)
        if (left is None) == (right is None):
            return mask
        expr, threshold, swapped = (a, right, False) if left is None else (b, left, True)
        if not -(1 << 31) <= threshold < (1 << 31):
            return mask
        rules = self.groups.setdefault(expr, [])
        rules.append((op, threshold, swapped, mask))
        if len(rules) > 1:
            points = {-(1 << 31), (1 << 31) - 1}
            for _, k, _, _ in rules:
                points.update(v for v in (k - 1, k, k + 1) if -(1 << 31) <= v < (1 << 31))
            possible = 0
            for v in points:
                bits = ALL
                for operator, k, reverse, bit in rules:
                    yes = v == k if operator == "==" else k < v if reverse else v < k
                    bits &= bit if yes else ALL ^ bit
                possible |= bits
            self.valid &= possible
        return mask


class PartialIntMethod:
    def __init__(self, program):
        self.program = program
        self.types = program.parameters
        self.local_types = dict(self.types)
        self.space = IntFacts(self.types)
        self.evaluator = ExpressionEngine(self.types)
        self.returns = {}
        self.steps = 0

    def substitute(self, node, env, depth=0):
        if depth > 24 or getattr(node, "selectors", None) or getattr(node, "postfix_operators", None):
            raise OutsideFragment
        prefixes = getattr(node, "prefix_operators", None) or []
        if any(v not in ("+", "-", "~", "!") for v in prefixes):
            raise OutsideFragment
        if isinstance(node, tree.MemberReference) and not node.qualifier and node.member in env:
            value = env[node.member]
            if value is None:
                raise OutsideFragment
            if not prefixes:
                return value
            value = copy(value)
            value.prefix_operators = list(prefixes) + list(
                getattr(value, "prefix_operators", None) or []
            )
            return value
        if isinstance(node, tree.Literal):
            if self.evaluator.kind(node) not in ("int", "boolean"):
                raise OutsideFragment
            return node
        value = copy(node)
        if isinstance(node, tree.BinaryOperation):
            value.operandl = self.substitute(node.operandl, env, depth + 1)
            value.operandr = self.substitute(node.operandr, env, depth + 1)
            if (
                node.operator in ("+", "-", "*", "&", "|", "^")
                and isinstance(value.operandl, tree.Literal)
                and isinstance(value.operandr, tree.Literal)
                and self.evaluator.kind(value) == "int"
            ):
                folded = self.evaluator.evaluate(value, {})
                return tree.Literal(value=str(abs(folded)), prefix_operators=["-"] if folded < 0 else [])
            return value
        if (
            isinstance(node, tree.MethodInvocation)
            and node.qualifier == "Math"
            and node.member == "abs"
            and len(node.arguments) == 1
            and bare(node)
        ):
            value.arguments = [self.substitute(node.arguments[0], env, depth + 1)]
            return value
        raise OutsideFragment

    def values(self, node, env, mask, kind):
        if isinstance(node, tree.TernaryExpression) and bare(node):
            pred = self.substitute(node.condition, env)
            if (
                kind == "int"
                and isinstance(pred, tree.BinaryOperation)
                and pred.operator == "<"
                and bare(pred)
                and isinstance(pred.operandr, tree.Literal)
                and expression_source(pred.operandr) == "0"
            ):
                positive = self.substitute(node.if_false, env)
                negative = self.substitute(node.if_true, env)
                if (
                    expression_source(pred.operandl) == expression_source(positive)
                    and expression_source(negative) == "-" + expression_source(positive)
                    and self.evaluator.kind(positive) == "int"
                ):
                    node = tree.MethodInvocation(qualifier="Math", member="abs", arguments=[positive])
                    _, domain = self.space.integer(positive)
                    if mask & self.space.valid & ~domain:
                        raise OutsideFragment
                    return [(mask, node)]
            yes, no = self.split(pred, mask)
            return (self.values(node.if_true, env, yes, kind) if yes else []) + (
                self.values(node.if_false, env, no, kind) if no else []
            )
        value = self.substitute(node, env)
        if len(expression_source(value)) > 180:
            raise OutsideFragment
        if kind == "boolean":
            truth, defined = self.space.boolean(value)
        else:
            _, defined = self.space.integer(value)
        active = mask & self.space.valid
        if active & ~defined:
            raise OutsideFragment
        if kind == "boolean" and (active & truth) in (0, active):
            value = tree.Literal(value="true" if active & truth else "false")
        return [(active, value)]

    def split(self, pred, mask):
        truth, defined = self.space.boolean(pred)
        active = mask & self.space.valid
        if active & ~defined:
            raise OutsideFragment
        return active & truth, active & ~truth

    def flow(self, statements, state, mask):
        if not mask or not mask & self.space.valid:
            return []
        active = [(mask, state)]
        for stmt in statements:
            outgoing = []
            for bits, env in active:
                self.steps += 1
                if self.steps > 128:
                    raise OutsideFragment
                if isinstance(stmt, tree.BlockStatement):
                    outgoing.extend(self.flow(stmt.statements or [], env, bits))
                elif isinstance(stmt, tree.IfStatement):
                    yes, no = self.split(self.substitute(stmt.condition, env), bits)
                    outgoing.extend(self.flow([stmt.then_statement], env, yes))
                    outgoing.extend(
                        self.flow([stmt.else_statement], env, no) if stmt.else_statement else [(no, env)]
                    )
                elif isinstance(stmt, tree.ReturnStatement):
                    for group, value in self.values(
                        stmt.expression, env, bits, self.program.return_type
                    ):
                        self.returns.setdefault(expression_source(value), []).append(
                            (group, value, id(stmt))
                        )
                elif isinstance(stmt, tree.LocalVariableDeclaration):
                    if (
                        stmt.type.name not in ("int", "boolean")
                        or stmt.type.dimensions
                        or len(stmt.declarators) != 1
                    ):
                        raise OutsideFragment
                    d = stmt.declarators[0]
                    kind = stmt.type.name
                    if (
                        d.dimensions
                        or d.name in env
                        or self.local_types.setdefault(d.name, kind) != kind
                    ):
                        raise OutsideFragment
                    vals = (
                        self.values(d.initializer, env, bits, kind) if d.initializer else [(bits, None)]
                    )
                    outgoing.extend((b, {**env, d.name: v}) for b, v in vals)
                elif isinstance(stmt, tree.StatementExpression) and isinstance(
                    stmt.expression, tree.Assignment
                ):
                    a = stmt.expression
                    if (
                        not isinstance(a.expressionl, tree.MemberReference)
                        or not bare(a.expressionl)
                        or a.expressionl.qualifier
                    ):
                        raise OutsideFragment
                    name = a.expressionl.member
                    if (
                        name not in env
                        or a.type not in ("=", "+=", "-=", "*=")
                        or (a.type != "=" and self.local_types[name] != "int")
                    ):
                        raise OutsideFragment
                    rhs = (
                        a.value
                        if a.type == "="
                        else tree.BinaryOperation(
                            operandl=a.expressionl, operator=a.type[0], operandr=a.value
                        )
                    )
                    outgoing.extend(
                        (b, {**env, name: v})
                        for b, v in self.values(rhs, env, bits, self.local_types[name])
                    )
                else:
                    raise OutsideFragment
            active = [(b, env) for b, env in outgoing if b & self.space.valid]
        return active

    def specialize(self, scenario):
        env = {n: tree.MemberReference(member=n, qualifier="") for n in self.types}
        truth, defined = self.space.boolean(parse_expression(scenario.testing_condition))
        if truth & ~defined & self.space.valid:
            return None
        active = self.flow(self.program.method.body, env, truth & defined)
        if active:
            return None
        candidates = [
            (source, mask & self.space.valid, value, site)
            for source, group in self.returns.items()
            for mask, value, site in group
            if mask & self.space.valid
        ]
        if len({source for source, _, _, _ in candidates}) != 1:
            return None
        covered = 0
        for _, mask, _, _ in candidates:
            covered |= mask
        if truth & defined & self.space.valid & ~covered:
            return None
        source, _, expr, _ = candidates[0]
        if len(source) > 180 or "Math." in source:
            return None
        statement = tree.ReturnStatement(expression=expr)
        proof = {
            "method": "int local substitution and scenario guard implication",
            "kind": "Return",
            "predicates": [list(k) for k in self.space.atoms],
            "selected_return": source,
            "testing_mask": hex(truth & defined),
            "consistent_mask": hex(self.space.valid),
            "returned_mask": hex(covered),
            "result": "equivalent_on_scenario",
        }
        return [statement], {id(statement): {site for _, _, _, site in candidates}}, proof


def scalar_residual(program, scenario):
    body = program.method.body or []
    if (
        not body
        or not isinstance(body[0], tree.LocalVariableDeclaration)
        or not any(isinstance(stmt, tree.IfStatement) for stmt in body)
        or program.return_type not in ("int", "boolean")
        or set(program.parameters.values()) - {"int"}
        or program.tree.imports
        or program.tree.package
        or len(program.tree.types) != 1
        or any(isinstance(v, tree.TypeDeclaration) for v in program.class_decl.body)
        or program.class_name == "Math"
        or "Math" in program.parameters
    ):
        return None
    try:
        return PartialIntMethod(program).specialize(scenario)
    except (OutsideFragment, FSFToolError, ValueError, ArithmeticError, RecursionError):
        return None

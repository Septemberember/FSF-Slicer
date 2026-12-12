from javalang import tree

from .errors import FSFToolError
from .expression import collect_uses, ExpressionEngine, INTEGER_TYPES, parse_expression
from .java_frontend import expression_source


class OutsideFragment(Exception):
    pass


MAX_ATOMS = 8
VALUATIONS = 1 << MAX_ATOMS
ALL = (1 << VALUATIONS) - 1
MASKS = tuple(sum(1 << n for n in range(VALUATIONS) if n & (1 << i)) for i in range(MAX_ATOMS))


class GuardSpace:
    def __init__(self, types):
        self.types = types
        self.atoms = {}

    def atom(self, key):
        if key not in self.atoms:
            if len(self.atoms) >= MAX_ATOMS:
                raise OutsideFragment
            self.atoms[key] = MASKS[len(self.atoms)]
        return self.atoms[key]

    def integer(self, node):
        if getattr(node, "selectors", None) or getattr(node, "postfix_operators", None):
            raise OutsideFragment
        if any(op not in {"+", "-", "~"} for op in getattr(node, "prefix_operators", None) or []):
            raise OutsideFragment
        defined = ALL
        if isinstance(node, tree.MemberReference):
            if node.qualifier or self.types.get(node.member) not in INTEGER_TYPES:
                raise OutsideFragment
        elif isinstance(node, tree.Literal):
            if ExpressionEngine({}).kind(node) not in INTEGER_TYPES:
                raise OutsideFragment
        elif isinstance(node, tree.BinaryOperation) and node.operator in {
            "+",
            "-",
            "*",
            "%",
            "/",
            "&",
            "|",
            "^",
            "<<",
            ">>",
            ">>>",
        }:
            _, left_domain = self.integer(node.operandl)
            denominator, right_domain = self.integer(node.operandr)
            defined = left_domain & right_domain
            if node.operator in {"%", "/"}:
                if isinstance(node.operandr, tree.Literal):
                    if ExpressionEngine({}).evaluate(node.operandr, {}) == 0:
                        defined = 0
                else:
                    equal_zero = self.atom(("==", *sorted((denominator, "0"))))
                    defined &= ALL ^ equal_zero
        else:
            raise OutsideFragment
        return expression_source(node), defined

    def boolean(self, node):
        if getattr(node, "selectors", None) or getattr(node, "postfix_operators", None):
            raise OutsideFragment
        prefixes = getattr(node, "prefix_operators", None) or []
        if any(op != "!" for op in prefixes):
            raise OutsideFragment
        domain = ALL
        if (
            isinstance(node, tree.MemberReference)
            and not node.qualifier
            and self.types.get(node.member) == "boolean"
        ):
            value = self.atom(("boolean", node.member))
        elif isinstance(node, tree.Literal) and node.value in {"true", "false"}:
            value = ALL if node.value == "true" else 0
        elif isinstance(node, tree.BinaryOperation) and node.operator in {"&&", "||", "&", "|", "^"}:
            a, da = self.boolean(node.operandl)
            b, db = self.boolean(node.operandr)
            if node.operator in {"&&", "&"}:
                value = a & b
                domain = da & ((ALL ^ a) | db) if node.operator == "&&" else da & db
            elif node.operator in {"||", "|"}:
                value = a | b
                domain = da & (a | db) if node.operator == "||" else da & db
            else:
                value, domain = a ^ b, da & db
        elif isinstance(node, tree.BinaryOperation) and node.operator in {
            "<",
            "<=",
            ">",
            ">=",
            "==",
            "!=",
        }:
            a, da = self.integer(node.operandl)
            b, db = self.integer(node.operandr)
            domain = da & db
            op = node.operator
            if op in {"==", "!="}:
                value = self.atom(("==", *sorted((a, b))))
            else:
                left, right = (b, a) if op in {">", "<="} else (a, b)
                value = self.atom(("<", left, right))
            if op in {"!=", "<=", ">="}:
                value ^= ALL
        else:
            raise OutsideFragment
        return (value ^ ALL if len(prefixes) % 2 else value), domain


class ReturnTree:
    def __init__(self, program):
        self.types = program.parameters
        self.return_type = program.return_type
        self.boolean_return = self.return_type == "boolean"
        self.ids = {}
        self.uses = {}
        self.root = self.sequence(program.method.body or [])

    @classmethod
    def from_program(cls, program):
        if not program.method.body or not isinstance(
            program.method.body[0], (tree.IfStatement, tree.ReturnStatement)
        ):
            return None
        try:
            return cls(program)
        except OutsideFragment:
            return None

    def sequence(self, nodes):
        if not nodes:
            raise OutsideFragment
        first, *rest = nodes
        if isinstance(first, tree.BlockStatement):
            return self.sequence([*first.statements, *rest])
        self.ids[id(first)] = len(self.types) + 1 + len(self.ids)
        if isinstance(first, tree.ReturnStatement) and not rest and first.expression is not None:
            self.uses[id(first)] = collect_uses(first.expression)
            return first, None, None
        if not isinstance(first, tree.IfStatement) or (first.else_statement is not None and rest):
            raise OutsideFragment
        self.uses[id(first)] = collect_uses(first.condition)
        yes = self.sequence([first.then_statement])
        no = self.sequence([first.else_statement] if first.else_statement is not None else rest)
        return first, yes, no

    def core(self, relevant):
        used, sites = set(), set()

        def walk(branch, depends):
            stmt, yes, no = branch
            here = self.uses[id(stmt)] & relevant
            used.update(here)
            if depends or here:
                sites.add(self.ids[id(stmt)])
            if yes is not None:
                walk(yes, depends or bool(here))
                walk(no, depends or bool(here))

        walk(self.root, False)
        return sites | {i for i, name in enumerate(self.types, 1) if name in used}

    def specialize(self, scenario):
        space = GuardSpace(self.types)
        results, retained, choices, proofs = {}, set(), {}, []
        try:
            region, valid = space.boolean(parse_expression(scenario.testing_condition))
            if not region or region & ~valid:
                return None
            pending = [(self.root, region)]
            while pending:
                (stmt, yes, no), active = pending.pop()
                if yes is not None:
                    condition, defined = space.boolean(stmt.condition)
                    if not active & defined:
                        results[None] = None
                        retained.add(id(stmt))
                        if len(results) > 1:
                            return None
                        continue
                    if active & ~defined:
                        return None
                    yes_mask, no_mask = active & condition, active & ~condition
                    if yes_mask and no_mask:
                        pending.append((yes, yes_mask))
                        pending.append((no, no_mask))
                    else:
                        choices[id(stmt)] = bool(yes_mask)
                        proofs.append(
                            {
                                "line": stmt.position.line,
                                "kind": "IfStatement",
                                "selected": bool(yes_mask),
                                "method": "propositional guard implication",
                                "result": "unsat",
                                "path_mask": hex(active),
                                "condition_mask": hex(condition),
                            }
                        )
                        pending.append((yes if yes_mask else no, active))
                else:
                    expression = stmt.expression
                    if self.boolean_return:
                        try:
                            truth, defined = space.boolean(expression)
                        except OutsideFragment:
                            return None
                        else:
                            if active & ~defined == 0 and (active & truth) in (0, active):
                                expression = tree.Literal(value="true" if active & truth else "false")
                    else:
                        _, defined = space.integer(expression)
                    if active & defined:
                        results[expression_source(expression)] = expression
                    else:
                        results[None] = None
                    retained.add(id(stmt))
                    if len(results) > 1:
                        return None
        except (OutsideFragment, FSFToolError, ValueError):
            return None
        if len(results) != 1:
            return None
        text, expression = next(iter(results.items()))
        observation = "return"
        if text is None:
            observation = "java.lang.ArithmeticException"
            if self.boolean_return:
                text = "(1 / 0) == 0"
            elif self.return_type in {"byte", "short", "char"}:
                text = "(" + self.return_type + ")(1 / 0)"
            elif self.return_type in {"int", "long", "double"}:
                text = "1 / 0"
            else:
                return None
            expression = parse_expression(text)
        if self.root[1] is None and text == expression_source(self.root[0].expression):
            return None
        proof = {
            "kind": "ReturnTree",
            "method": "propositional guard implication",
            "predicates_lsb_first": [list(k) for k in space.atoms],
            "testing_mask": hex(region),
            "selected_return": text,
            "observation": observation,
            "result": "equivalent_on_scenario",
        }
        proofs.append(proof)
        return tree.ReturnStatement(expression=expression), retained, choices, proofs


def forced_guard_path(program, scenario):
    from .pruning import BranchPruner

    space = GuardSpace(dict(program.parameters))
    try:
        active, defined = space.boolean(parse_expression(scenario.testing_condition))
        if not active or active & ~defined:
            return None
        choices, proofs = {}, []
        pending = list(reversed(program.method.body or ()))
        while pending:
            stmt = pending.pop()
            if isinstance(stmt, tree.BlockStatement):
                pending.extend(reversed(stmt.statements))
            elif isinstance(stmt, (tree.ReturnStatement, tree.ThrowStatement)):
                break
            elif isinstance(stmt, (tree.LocalVariableDeclaration, tree.StatementExpression)):
                for name in BranchPruner.modified(stmt):
                    space.types.pop(name, None)
            elif isinstance(stmt, (tree.IfStatement, tree.WhileStatement)):
                mask, valid = space.boolean(stmt.condition)
                if active & ~valid or (active & mask) not in (0, active):
                    return None
                selected = bool(active & mask)
                if isinstance(stmt, tree.WhileStatement):
                    if selected:
                        return None
                else:
                    successor = stmt.then_statement if selected else stmt.else_statement
                    if successor is not None:
                        pending.append(successor)
                choices[id(stmt)] = selected
                proofs.append(
                    {
                        "line": stmt.position.line,
                        "kind": type(stmt).__name__,
                        "method": "propositional guard implication",
                        "selected": selected,
                        "path_mask": hex(active),
                        "condition_mask": hex(mask),
                        "defined_mask": hex(valid),
                        "result": "unsat",
                    }
                )
            else:
                return None
    except (OutsideFragment, FSFToolError, ValueError):
        return None
    if not choices:
        return None
    proofs[0]["predicates_lsb_first"] = [list(key) for key in space.atoms]
    return choices, proofs

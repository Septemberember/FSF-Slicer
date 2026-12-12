from operator import and_, or_, xor

from javalang import tree

from .expression import parse_expression


class _OutsideBooleanFragment(Exception):
    pass


class BooleanTable:
    def __init__(self, parameters):
        self.parameters = tuple(parameters)
        self.count = 1 << len(parameters)
        self.universe = (1 << self.count) - 1
        self.inputs = {
            name: sum(1 << i for i in range(self.count) if i & (1 << position))
            for position, name in enumerate(parameters)
        }
        self.sites = []
        self.true_outputs = 0

    @classmethod
    def from_program(cls, program):
        parameters = program.parameters
        if (
            program.return_type != "boolean"
            or len(parameters) > 6
            or any(kind != "boolean" for kind in parameters.values())
        ):
            return None
        table = cls(parameters)
        try:
            pending = table.walk(program.method.body, table.universe)
        except _OutsideBooleanFragment:
            return None
        return table if pending == 0 else None

    def expression(self, node):
        if getattr(node, "selectors", None) or getattr(node, "postfix_operators", None):
            raise _OutsideBooleanFragment
        prefixes = getattr(node, "prefix_operators", None) or []
        if any(op != "!" for op in prefixes):
            raise _OutsideBooleanFragment
        if isinstance(node, tree.Literal) and node.value in {"true", "false"}:
            bits = self.universe if node.value == "true" else 0
        elif (
            isinstance(node, tree.MemberReference) and not node.qualifier and node.member in self.inputs
        ):
            bits = self.inputs[node.member]
        elif isinstance(node, tree.BinaryOperation) and node.operator in {
            "&&",
            "&",
            "||",
            "|",
            "^",
            "==",
            "!=",
        }:
            left, right = self.expression(node.operandl), self.expression(node.operandr)
            operations = {"&&": and_, "&": and_, "||": or_, "|": or_, "^": xor, "!=": xor, "==": xor}
            bits = operations[node.operator](left, right)
            if node.operator == "==":
                bits ^= self.universe
        elif isinstance(node, tree.TernaryExpression):
            cond = self.expression(node.condition)
            bits = (cond & self.expression(node.if_true)) | (~cond & self.expression(node.if_false))
        else:
            raise _OutsideBooleanFragment
        return bits ^ self.universe if len(prefixes) % 2 else bits

    def walk(self, node, active):
        if not active or node is None:
            return active
        if isinstance(node, list):
            for child in node:
                active = self.walk(child, active)
            return active
        if isinstance(node, tree.BlockStatement):
            return self.walk(node.statements, active)
        if isinstance(node, tree.IfStatement):
            test = self.expression(node.condition)
            return self.walk(node.then_statement, active & test) | self.walk(
                node.else_statement, active & ~test
            )
        if isinstance(node, tree.ReturnStatement):
            self.true_outputs |= active & self.expression(node.expression)
            self.sites.append((node, active))
            return 0
        raise _OutsideBooleanFragment

    def constant_return(self, scenario):
        try:
            region = self.expression(parse_expression(scenario.testing_condition))
        except _OutsideBooleanFragment:
            return None
        outputs = self.true_outputs & region
        if not region or outputs not in (0, region):
            return None
        value = bool(outputs)
        node = tree.ReturnStatement(expression=tree.Literal(value=str(value).lower()))
        provenance = {id(node): {id(site) for site, active in self.sites if active & region}}
        proof = {
            "kind": "ConstantReturn",
            "method": "exhaustive Boolean truth table",
            "parameters_lsb_first": self.parameters,
            "number_of_valuations": self.count,
            "testing_mask": hex(region),
            "true_return_mask": hex(self.true_outputs),
            "selected": value,
            "result": "constant_on_scenario",
        }
        return [node], provenance, proof

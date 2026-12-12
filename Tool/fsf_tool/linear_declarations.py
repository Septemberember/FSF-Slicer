from javalang import tree

from .decision_tree import ALL, GuardSpace, OutsideFragment
from .errors import FSFToolError
from .expression import INTEGER_TYPES, collect_uses
from .residual import forward_return_temporaries


class LinearDeclarations:
    @classmethod
    def from_program(cls, program):
        body = program.method.body or []
        if (
            len(body) < 2
            or not isinstance(body[-1], tree.ReturnStatement)
            or not all(isinstance(s, tree.LocalVariableDeclaration) for s in body[:-1])
        ):
            return None
        try:
            return cls(program, body)
        except (OutsideFragment, FSFToolError, ValueError):
            return None

    def __init__(self, program, body):
        self.program = program
        self.body = body
        types = dict(program.parameters)
        self.params = {name: i for i, name in enumerate(types, 1)}
        last = dict(self.params)
        self.ids = {}
        self.predecessors = {}
        observable = set()
        space = GuardSpace(types)
        for i, stmt in enumerate(body, len(last) + 1):
            if isinstance(stmt, tree.ReturnStatement):
                expr = stmt.expression
                name = None
                observable.add(i)
            else:
                if (
                    len(stmt.declarators) != 1
                    or stmt.type.dimensions
                    or stmt.type.name not in INTEGER_TYPES
                ):
                    raise OutsideFragment
                decl = stmt.declarators[0]
                name = decl.name
                if name in types or decl.dimensions:
                    raise OutsideFragment
                expr = decl.initializer
            _, defined = space.integer(expr)
            if defined != ALL:
                observable.add(i)
            uses = collect_uses(expr)
            self.predecessors[i] = {last[key] for key in uses}
            self.ids[id(stmt)] = i
            if name is not None:
                last[name], types[name] = i, stmt.type.name
        self.backward = self.closure({self.ids[id(body[-1])]})
        self.emitted = self.closure(observable)

    def closure(self, nodes):
        kept = set(nodes)
        for i, preds in reversed(self.predecessors.items()):
            if i in kept:
                kept.update(preds)
        return kept

    def residual(self, relevant):
        reachable = {self.params[name] for name in relevant if name in self.params}
        for i, preds in self.predecessors.items():
            if not preds.isdisjoint(reachable):
                reachable.add(i)
        nodes = [s for s in self.body if self.ids[id(s)] in self.emitted]
        nodes, provenance = forward_return_temporaries(nodes, self.program)
        changed = bool(provenance) or len(nodes) != len(self.body)
        return nodes, provenance, self.backward & reachable, changed

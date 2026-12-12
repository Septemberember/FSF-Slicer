from collections import deque
from itertools import product
import javalang as jl


class ControlFlowGraph:
    ENTRY = 0
    EXIT = -1

    def __init__(self, program, nodes, node_ids, parameters):
        self.nodes = nodes
        self.ids = node_ids
        self.edges = {i: set() for i in [self.ENTRY, self.EXIT, *nodes]}
        first = self.sequence(program.method.body or [], self.EXIT, None, None)
        for param in reversed(list(parameters.values())):
            self.edges[param].add(first)
            first = param
        self.edges[self.ENTRY].add(first)
        self.reverse = {i: set() for i in self.edges}
        for a, targets in self.edges.items():
            for b in targets:
                self.reverse[b].add(a)

    def sequence(self, statements, follow, brk, cont):
        for node in reversed(statements):
            follow = self.statement(node, follow, brk, cont)
        return follow

    def statement(self, node, follow, brk, cont):
        if node is None:
            return follow
        if isinstance(node, jl.tree.BlockStatement):
            return self.sequence(node.statements, follow, brk, cont)
        i = self.ids[id(node)]
        if isinstance(node, (jl.tree.ReturnStatement, jl.tree.ThrowStatement)):
            self.edges[i].add(self.EXIT)
        elif isinstance(node, jl.tree.BreakStatement):
            self.edges[i].add(brk if brk is not None else self.EXIT)
        elif isinstance(node, jl.tree.ContinueStatement):
            self.edges[i].add(cont if cont is not None else self.EXIT)
        elif isinstance(node, jl.tree.IfStatement):
            self.edges[i].update(
                [
                    self.statement(node.then_statement, follow, brk, cont),
                    self.statement(node.else_statement, follow, brk, cont),
                ]
            )
        elif isinstance(node, (jl.tree.WhileStatement, jl.tree.DoStatement, jl.tree.ForStatement)):
            body = self.statement(node.body, i, follow, i)
            self.edges[i].update([body, follow])
            if isinstance(node, jl.tree.DoStatement):
                return body
        elif isinstance(node, jl.tree.SwitchStatement):
            next_case = follow
            for case in reversed(node.cases):
                next_case = self.sequence(case.statements, next_case, follow, cont)
                self.edges[i].add(next_case)
            if not any(not case.case for case in node.cases):
                self.edges[i].add(follow)
        else:
            self.edges[i].add(follow)
        return i

    def _is_chain(self):
        previous = self.ENTRY
        for i, node in self.nodes.items():
            if (
                len(self.edges[previous]) != 1
                or i not in self.edges[previous]
                or isinstance(node.ast, jl.tree.ForStatement)
            ):
                return False
            previous = i
        return self.edges[previous] == {self.EXIT}

    def _chain_data(self, forward, reverse):
        latest = {}
        result = set()
        for i, node in self.nodes.items():
            for name in node.uses:
                source = latest.get(name)
                if source is not None:
                    result.add((source, i))
                    if forward is not None:
                        forward[source].add(i)
                        reverse[i].add(source)
            for name in node.defs:
                latest[name] = i
        return result

    def data_edges(self, forward=None, reverse=None):
        if (forward is None) != (reverse is None):
            raise ValueError("Supply both adjacency maps or neither.")
        if self._is_chain():
            return self._chain_data(forward, reverse)
        generated = dict.fromkeys(self.edges, 0)
        by_name = {}
        sites = []
        for i, node in self.nodes.items():
            for name in sorted(node.defs):
                bit = 1 << len(sites)
                sites.append(i)
                generated[i] |= bit
                by_name[name] = by_name.get(name, 0) | bit
        kill = dict.fromkeys(self.edges, 0)
        for i, node in self.nodes.items():
            if not isinstance(node.ast, jl.tree.ForStatement):
                for name in node.defs:
                    kill[i] |= by_name[name]
        incoming = {}
        outgoing = {self.ENTRY: 0}
        for i in self.nodes:
            reaching = 0
            for pred in self.reverse[i]:
                if pred not in outgoing:
                    break
                reaching |= outgoing[pred]
            else:
                incoming[i] = reaching
                outgoing[i] = (reaching & ~kill[i]) | generated[i]
                continue
            incoming = self._fixed_point(generated, kill)
            break
        groups = {}
        result = set()
        for i, node in self.nodes.items():
            for name in node.uses:
                bits = incoming[i] & by_name.get(name, 0)
                if not bits:
                    continue
                if bits & (bits - 1):
                    groups.setdefault(bits, []).append(i)
                else:
                    source = sites[bits.bit_length() - 1]
                    result.add((source, i))
                    if forward is not None:
                        forward[source].add(i)
                        reverse[i].add(source)
        for bits, targets in groups.items():
            sources = []
            while bits:
                bit = bits & -bits
                sources.append(sites[bit.bit_length() - 1])
                bits ^= bit
            if forward is not None:
                for source in sources:
                    forward[source].update(targets)
                for target in targets:
                    reverse[target].update(sources)
            result.update(product(sources, targets))
        return result

    def _fixed_point(self, generated, kill):
        incoming = dict.fromkeys(self.edges, 0)
        outgoing = dict.fromkeys(self.edges, 0)
        queue, queued = deque(self.edges), set(self.edges)
        while queue:
            i = queue.popleft()
            queued.remove(i)
            reaching = 0
            for pred in self.reverse[i]:
                reaching |= outgoing[pred]
            incoming[i] = reaching
            updated = (reaching & ~kill[i]) | generated[i]
            if updated != outgoing[i]:
                outgoing[i] = updated
                for child in self.edges[i]:
                    if child not in queued:
                        queue.append(child)
                        queued.add(child)
        return incoming

    def control_edges(self):
        if all(len(targets) <= 1 for targets in self.edges.values()):
            if all(
                targets == {self.EXIT} or not targets or all(target > i for target in targets)
                for i, targets in self.edges.items()
            ):
                return set()
        ids = list(self.edges)
        bit = {node: 1 << pos for pos, node in enumerate(ids)}
        universe = (1 << len(ids)) - 1
        post = dict.fromkeys(ids, universe)
        post[self.EXIT] = bit[self.EXIT]
        reaches_exit, queue = {self.EXIT}, [self.EXIT]
        while queue:
            for parent in self.reverse[queue.pop()]:
                if parent not in reaches_exit:
                    reaches_exit.add(parent)
                    queue.append(parent)
        successors = {
            i: targets | ({self.EXIT} if i not in reaches_exit else set())
            for i, targets in self.edges.items()
        }
        order = sorted((i for i in ids if i != self.EXIT), reverse=True)
        changed = True
        while changed:
            changed = False
            for i in order:
                intersection = universe
                for child in successors[i] or {self.EXIT}:
                    intersection &= post[child]
                value = bit[i] | intersection
                if value != post[i]:
                    post[i] = value
                    changed = True
        result = set()
        for a, targets in successors.items():
            if len(targets) <= 1 or a not in self.nodes:
                continue
            for b in targets:
                bits = post[b] & ~post[a]
                while bits:
                    member = bits & -bits
                    n = ids[member.bit_length() - 1]
                    if n in self.nodes:
                        result.add((a, n))
                    bits ^= member
        return result

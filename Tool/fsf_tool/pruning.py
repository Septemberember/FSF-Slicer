import javalang as jl
import z3

from .java_parser import walk_nodes
from .guard_proof import conjuncts, float_comparison, implied_path

from .java_frontend import switch_suffix
from .expression import ExpressionEngine, cast_value, make_symbol, type_to_string


class BranchPruner:
    def __init__(self, spec, symbols, domain):
        self.spec = spec
        self.symbols = symbols
        self.domain = domain
        self.types = {n: v.type for n, v in spec.inputs.items()}
        self.solver = None
        self.cache = {}
        self.last_witness = None
        self.unknown_checks = 0
        self.loop_number = 0
        self.loop_witness_substitutions = ()
        self.decisions = {}
        self.removable_loop_initializers = set()
        self.proofs = []

    def impossible(self, formula):
        formula = z3.simplify(z3.And(self.domain, formula))
        if z3.is_false(formula) or z3.is_true(formula):
            return z3.is_false(formula)
        if formula not in self.cache:
            bindings = {}
            if z3.is_and(formula):
                for term in formula.children():
                    if z3.is_eq(term):
                        left, right = term.children()
                        if z3.is_bv_value(left):
                            left, right = right, left
                        if (
                            z3.is_const(left)
                            and z3.is_bv(left)
                            and not z3.is_bv_value(left)
                            and z3.is_bv_value(right)
                        ):
                            bindings[left] = right
            reduced = z3.simplify(z3.substitute(formula, *bindings.items())) if bindings else formula
            if z3.is_false(reduced) or z3.is_true(reduced):
                self.cache[formula] = z3.is_false(reduced)
                return self.cache[formula]
            if self.last_witness is not None:
                if z3.is_true(self.last_witness.eval(formula, model_completion=True)):
                    return False
                for values in self.loop_witness_substitutions:
                    candidate = z3.substitute(formula, *values)
                    if z3.is_true(self.last_witness.eval(candidate, model_completion=True)):
                        self.cache[formula] = False
                        return False
            if self.solver is None:
                self.solver = z3.SimpleSolver(ctx=z3.Context())
                self.solver.set(
                    timeout=self.spec.config.solver_timeout_ms,
                    random_seed=self.spec.config.random_seed,
                    rlimit=self.spec.config.pruning_resource_limit,
                )
            self.solver.push()
            self.solver.add(reduced.translate(self.solver.ctx))
            result = self.solver.check()
            if result == z3.unknown:
                self.unknown_checks += 1
            if result == z3.sat:
                self.last_witness = self.solver.model().translate(formula.ctx)
            self.cache[formula] = result == z3.unsat
            self.solver.pop()
        return self.cache[formula]

    def expression(self, node, env, path):
        engine = ExpressionEngine(self.types)
        value = engine.evaluate(node, env)
        if engine.guards and not self.impossible(z3.And(path, z3.Not(z3.And(*engine.guards)))):
            raise ValueError("Expression may throw on this path.")
        return value

    def assigned_value(self, node, env, path, kind):
        engine = ExpressionEngine(self.types)
        value = cast_value(kind, engine.evaluate(node, env))
        return value, z3.And(path, *engine.guards) if engine.guards else path

    def condition(self, node, env, path):
        try:
            value = self.expression(node, env, path)
            if isinstance(value, bool) or z3.is_bool(value):
                return value
        except Exception:
            for name in self.modified(node):
                env.pop(name, None)
        return None

    def record(self, node, selected, obligation):
        self.decisions[id(node)] = selected
        self.proofs.append(
            {
                "line": getattr(node.position, "line", None),
                "kind": type(node).__name__,
                "selected": selected,
                "obligation": z3.simplify(z3.And(self.domain, obligation)).sexpr(),
                "result": "unsat",
            }
        )

    def run(self, statements, testing):
        self.walk_many(statements, dict(self.symbols), testing)
        return self.decisions

    def walk_many(self, statements, env, path):
        for node in statements:
            path = self.walk(node, env, path)
            if path is None:
                break
        return path

    def walk(self, node, env, path):
        if isinstance(node, jl.tree.BlockStatement):
            return self.walk_many(node.statements, env, path)
        if isinstance(node, jl.tree.VariableDeclaration):
            kind = type_to_string(node.type)
            for decl in node.declarators:
                self.types[decl.name] = kind
                env.pop(decl.name, None)
                if decl.initializer is not None:
                    try:
                        env[decl.name], path = self.assigned_value(decl.initializer, env, path, kind)
                    except Exception:
                        for name in self.modified(decl.initializer):
                            env.pop(name, None)
        elif isinstance(node, jl.tree.StatementExpression):
            return self.assign(node.expression, env, path)
        elif isinstance(node, jl.tree.IfStatement):
            return self.walk_if(node, env, path)
        elif isinstance(node, (jl.tree.WhileStatement, jl.tree.DoStatement, jl.tree.ForStatement)):
            self.walk_loop(node, env, path)
        elif isinstance(node, jl.tree.SwitchStatement):
            entry = self.switch_entry(node, env, path)
            if entry is not None:
                return self.walk_many(switch_suffix(node, entry), env, path)
            for name in self.modified(node):
                env.pop(name, None)
        elif isinstance(
            node,
            (
                jl.tree.ReturnStatement,
                jl.tree.ThrowStatement,
                jl.tree.BreakStatement,
                jl.tree.ContinueStatement,
            ),
        ):
            return None
        return path

    def assign(self, expr, env, path):
        if (
            isinstance(expr, jl.tree.Assignment)
            and isinstance(expr.expressionl, jl.tree.MemberReference)
            and not expr.expressionl.qualifier
            and not expr.expressionl.selectors
        ):
            name = expr.expressionl.member
            rhs = (
                expr.value
                if expr.type == "="
                else jl.tree.BinaryOperation(
                    operator=expr.type[:-1], operandl=expr.expressionl, operandr=expr.value
                )
            )
        elif isinstance(expr, jl.tree.MemberReference) and self.modified(expr):
            name = expr.member
            ops = (expr.prefix_operators or []) + (expr.postfix_operators or [])
            rhs = jl.tree.BinaryOperation(
                operator="-" if "--" in ops else "+",
                operandl=jl.tree.MemberReference(member=name),
                operandr=jl.tree.Literal(value="1"),
            )
        else:
            for name in self.modified(expr):
                env.pop(name, None)
            return path
        try:
            env[name], path = self.assigned_value(rhs, env, path, self.types.get(name, "int"))
        except Exception:
            for name in self.modified(expr):
                env.pop(name, None)
        return path

    def walk_if(self, node, env, path):
        condition = self.condition(node.condition, env, path)
        yes_path, no_path = path, path
        if condition is not None:
            yes_path = z3.And(path, condition)
            no_path = z3.And(path, z3.Not(condition))
            alternatives = [(False, yes_path, node.else_statement), (True, no_path, node.then_statement)]
            if z3.is_bool(condition) and float_comparison(condition):
                facts = conjuncts(z3.simplify(path))
                for selected, excluded, successor in alternatives:
                    wanted = condition if selected else z3.Not(condition)
                    if not implied_path(facts, z3.simplify(wanted)):
                        self.record(node, selected, excluded)
                        return self.walk(successor, env, path)
            if self.same(path, condition) or z3.is_false(z3.simplify(no_path)):
                alternatives.reverse()
            for selected, excluded, successor in alternatives:
                if self.impossible(excluded):
                    self.record(node, selected, excluded)
                    return self.walk(successor, env, path)

        yes, no = dict(env), dict(env)
        yes_exit = self.walk(node.then_statement, yes, yes_path)
        no_exit = self.walk(node.else_statement, no, no_path)
        env.clear()
        if yes_exit is None:
            env.update(no)
            return no_exit
        if no_exit is None:
            env.update(yes)
            return yes_exit
        for name in yes.keys() & no.keys():
            yes_value, no_value = yes[name], no[name]
            if self.same(yes_value, no_value):
                env[name] = yes_value
            elif condition is not None:
                sort = make_symbol(name, self.types[name]).sort()
                env[name] = z3.If(condition, sort.cast(yes_value), sort.cast(no_value))
        if yes_exit is yes_path and no_exit is no_path:
            return path
        return z3.simplify(z3.Or(yes_exit, no_exit))

    def switch_entry(self, node, env, path):
        try:
            selector = self.expression(node.expression, env, path)
            alternatives = []
            default = len(node.cases)
            for index, case in enumerate(node.cases):
                if case.case:
                    labels = [self.expression(label, env, path) for label in case.case]
                    alternatives.append((index, z3.Or(*[selector == value for value in labels])))
                else:
                    default = index
        except Exception:
            return None
        no_label = z3.Not(z3.Or(*[matches for _, matches in alternatives]))
        for index, matches in [*alternatives, (default, no_label)]:
            excluded = z3.And(path, z3.Not(matches))
            if self.impossible(excluded) and switch_suffix(node, index) is not None:
                self.record(node, index, excluded)
                return index
        return None

    def walk_loop(self, node, env, path):
        entry = dict(env)
        before_init = path
        declaration = None
        guard = None
        if isinstance(node, jl.tree.ForStatement):
            control = node.control
            if not isinstance(control, jl.tree.ForControl):
                return
            if isinstance(control.init, jl.tree.VariableDeclaration):
                declaration = control.init
                path = self.walk(declaration, entry, path)
            else:
                for expr in control.init or []:
                    path = self.assign(expr, entry, path)
            guard = control.condition
        elif isinstance(node, jl.tree.WhileStatement):
            guard = node.condition
        if guard is not None:
            value = self.condition(guard, entry, path)
            if (
                value is not None
                and value is not True
                and not (z3.is_bool(value) and z3.is_true(z3.simplify(value)))
            ):
                entry_taken = z3.And(path, value)
                if self.impossible(entry_taken):
                    self.record(node, False, entry_taken)
                    if declaration is not None and self.discardable_declaration(
                        declaration, entry, before_init, path
                    ):
                        self.removable_loop_initializers.add(id(node))
                    env.clear()
                    env.update(entry)
                    return

        modified = self.modified(node)
        for name in modified:
            env.pop(name, None)
        decisions = (
            jl.tree.IfStatement,
            jl.tree.SwitchStatement,
            jl.tree.ForStatement,
            jl.tree.WhileStatement,
            jl.tree.DoStatement,
        )
        if not any(isinstance(child, decisions) for child in walk_nodes(node.body)):
            return
        self.loop_number += 1
        loop_symbols = []
        for name in sorted(modified):
            if name in entry:
                sort = make_symbol(name, self.types[name]).sort()
                entry[name] = z3.Const(f"fsf.loop.{self.loop_number}.{name}", sort)
                if z3.is_bv(entry[name]):
                    loop_symbols.append(entry[name])
        old_witnesses = self.loop_witness_substitutions
        if loop_symbols and any(
            isinstance(child, jl.tree.BinaryOperation) and child.operator == "*"
            for child in walk_nodes(node.body)
        ):
            self.loop_witness_substitutions = tuple(
                tuple((sym, z3.BitVecVal(value, sym.size())) for sym in loop_symbols)
                for value in (0, 65535)
            )
        body_path = path
        if guard is not None:
            invariant = self.condition(guard, entry, path)
            if invariant is not None:
                body_path = z3.And(path, invariant)
        self.walk(node.body, entry, body_path)
        self.loop_witness_substitutions = old_witnesses

    def discardable_declaration(self, declaration, assigned, before, after):
        for decl in declaration.declarators:
            expr = decl.initializer
            if expr is None:
                continue
            if decl.name not in assigned or self.modified(expr):
                return False
            if any(isinstance(node, jl.tree.MethodInvocation) for node in walk_nodes(expr)):
                return False
        return before is after or self.impossible(z3.And(before, z3.Not(after)))

    @staticmethod
    def same(a, b):
        if isinstance(a, z3.AstRef) and isinstance(b, z3.AstRef):
            return z3.eq(a, b)
        if type(a) is float and type(b) is float:
            return a.hex() == b.hex()
        return type(a) == type(b) and not isinstance(a, z3.AstRef) and a == b

    @staticmethod
    def modified(node):
        result = set()
        for child in walk_nodes(node):
            if isinstance(child, jl.tree.VariableDeclarator):
                result.add(child.name)
            elif isinstance(child, jl.tree.Assignment) and isinstance(
                child.expressionl, jl.tree.MemberReference
            ):
                result.add(child.expressionl.member)
            elif isinstance(child, jl.tree.MemberReference) and any(
                op in {"++", "--"}
                for op in (child.prefix_operators or []) + (child.postfix_operators or [])
            ):
                result.add(child.member)
        return result

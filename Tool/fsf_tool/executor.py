from __future__ import annotations

from dataclasses import dataclass, field
from time import perf_counter_ns
from typing import Any

import javalang
import z3

from .errors import ExpressionError, UnsupportedJavaError
from .expression import ExpressionEngine, make_symbol, normalize_type, type_to_string, cast_value
from .java_frontend import JavaProgram, expression_source
from .models import FSFSpec
from .loop_summary import recognize, totals
from . import invariant_sum

EXCEPTION_CODES = {
    "java.lang.ArithmeticException": 1,
    "java.lang.IllegalArgumentException": 2,
    "java.lang.IllegalStateException": 3,
    "java.lang.RuntimeException": 4,
}


class _Break(Exception):
    pass


class _Continue(Exception):
    pass


class _Return(Exception):
    pass


class _BoundReached(Exception):
    pass


@dataclass(slots=True)
class ConcolicExecution:
    test_case: dict[str, Any]
    path_conditions: list[Any] = field(default_factory=list)
    trace: list[str] = field(default_factory=list)
    symbolic_env: dict[str, Any] = field(default_factory=dict)
    concrete_env: dict[str, Any] = field(default_factory=dict)
    variable_types: dict[str, str] = field(default_factory=dict)
    outputs: dict[str, Any] = field(default_factory=dict)
    concrete_outputs: dict[str, Any] = field(default_factory=dict)
    loop_iterations: int = 0
    symbolic_ns: int = 0
    summarized_loops: int = 0
    truncated: bool = False
    exception: str | None = None

    @property
    def path_condition(self) -> Any:
        return z3.And(*self.path_conditions) if self.path_conditions else z3.BoolVal(True)


class ConcolicExecutor:
    def __init__(
        self, program: JavaProgram, spec: FSFSpec, input_symbols: dict[str, Any] | None = None
    ) -> None:
        self.program = program
        self.spec = spec
        self.loop_plans = {}
        self.input_symbols = input_symbols or {
            name: make_symbol(name, variable.type) for name, variable in spec.inputs.items()
        }

    def execute(self, test_case: dict[str, Any]) -> ConcolicExecution:
        types = {name: variable.type for name, variable in self.spec.inputs.items()}
        result = ConcolicExecution(
            test_case=dict(test_case),
            symbolic_env=dict(self.input_symbols),
            concrete_env=dict(test_case),
            variable_types=types,
        )
        try:
            self._statements(self.program.method.body or [], result)
        except _Return:
            pass
        except _BoundReached:
            result.truncated = True
        except UnsupportedJavaError as exc:
            result.exception = "unsupported: " + str(exc)
        except ZeroDivisionError:
            result.exception = "java.lang.ArithmeticException"
        except Exception as exc:
            result.exception = f"unsupported: {type(exc).__name__}: {exc}"
        if not result.truncated and not (result.exception or "").startswith("unsupported:"):
            self._exports(result)
        return result

    def _evaluate(self, expression: Any, state: ConcolicExecution) -> tuple[Any, Any]:
        choices = []

        def record(value):
            if type(value) is not bool:
                raise UnsupportedJavaError("A concrete decision did not evaluate to a Boolean.")
            choices.append(value)
            return value

        try:
            concrete = ExpressionEngine(state.variable_types, choose=record).evaluate(
                expression, state.concrete_env
            )
        except (ZeroDivisionError, ExpressionError, UnsupportedJavaError):
            concrete = None
        decisions = iter(choices)

        def replay(condition):
            decision = next(decisions)
            self._record_condition(condition, decision, state)
            return decision

        started = perf_counter_ns()
        try:
            symbolic = ExpressionEngine(state.variable_types, choose=replay).evaluate(
                expression, state.symbolic_env
            )
            if concrete is None or next(decisions, None) is not None:
                raise UnsupportedJavaError("Symbolic evaluation diverged from the recorded expression.")
            return symbolic, concrete
        finally:
            state.symbolic_ns += perf_counter_ns() - started

    @staticmethod
    def _record_condition(condition, decision, state):
        if type(condition) is bool:
            if condition != decision:
                raise UnsupportedJavaError("Symbolic evaluation disagreed with the concrete decision.")
        else:
            state.path_conditions.append(condition if decision else z3.Not(condition))

    def _branch(self, condition, decision, state):
        started = perf_counter_ns()
        self._record_condition(condition, decision, state)
        state.symbolic_ns += perf_counter_ns() - started

    def _exports(self, state):
        returned = state.outputs.get("return_value")
        concrete_returned = state.concrete_outputs.get("return_value")
        for name, spec in self.spec.outputs.items():
            source = spec.source or ("return" if name == "return_value" else name)
            if source == "exception":
                if state.exception is None or state.exception in EXCEPTION_CODES:
                    if normalize_type(spec.type) == "boolean":
                        state.outputs[name] = state.exception is not None
                    else:
                        state.outputs[name] = EXCEPTION_CODES.get(state.exception, 0)
                    state.concrete_outputs[name] = state.outputs[name]
            elif source == "return" and returned is not None:
                state.outputs[name] = returned
                state.concrete_outputs[name] = concrete_returned
            elif source in state.symbolic_env:
                state.outputs[name] = state.symbolic_env[source]
                state.concrete_outputs[name] = state.concrete_env[source]

    def _statements(self, statements: list[Any], state: ConcolicExecution) -> None:
        for statement in statements:
            self._statement(statement, state)

    def _body(self, node: Any, state: ConcolicExecution) -> None:
        if node is None:
            return
        if isinstance(node, javalang.tree.BlockStatement):
            self._statements(node.statements, state)
        else:
            self._statement(node, state)

    def _statement(self, node: Any, state: ConcolicExecution) -> None:
        if isinstance(node, javalang.tree.BlockStatement):
            self._statements(node.statements, state)
            return
        if isinstance(node, javalang.tree.LocalVariableDeclaration):
            kind = type_to_string(node.type)
            for declarator in node.declarators:
                state.variable_types[declarator.name] = kind
                if declarator.initializer is None:
                    continue
                else:
                    sym, con = self._evaluate(declarator.initializer, state)
                self._assign(declarator.name, sym, con, state)
                state.trace.append(
                    f"assign {declarator.name} = {expression_source(declarator.initializer) if declarator.initializer else self._default(kind)}"
                )
            return
        if isinstance(node, javalang.tree.StatementExpression):
            self._statement_expression(node.expression, state)
            return
        if isinstance(node, javalang.tree.IfStatement):
            sym, con = self._evaluate(node.condition, state)
            decision = bool(con)
            self._branch(sym, decision, state)
            state.trace.append(f"branch {expression_source(node.condition)} -> {str(decision).lower()}")
            self._body(node.then_statement if decision else node.else_statement, state)
            return
        if isinstance(node, javalang.tree.WhileStatement):
            if not self._sum_loop(node, state):
                self._while(node.condition, node.body, state)
            return
        if isinstance(node, javalang.tree.DoStatement):
            while True:
                self._bounded_iteration(state)
                try:
                    self._body(node.body, state)
                except _Continue:
                    pass
                except _Break:
                    break
                sym, con = self._evaluate(node.condition, state)
                decision = bool(con)
                self._branch(sym, decision, state)
                state.trace.append(
                    f"do-while {expression_source(node.condition)} -> {str(decision).lower()}"
                )
                if not decision:
                    break
            return
        if isinstance(node, javalang.tree.ForStatement):
            self._for(node, state)
            return
        if isinstance(node, javalang.tree.ReturnStatement):
            if node.expression is not None:
                sym, con = self._evaluate(node.expression, state)
                started = perf_counter_ns()
                state.outputs["return_value"] = cast_value(self.program.return_type, sym)
                state.symbolic_ns += perf_counter_ns() - started
                state.concrete_outputs["return_value"] = cast_value(self.program.return_type, con)
                state.trace.append(f"return {expression_source(node.expression)}")
            raise _Return
        if isinstance(node, javalang.tree.BreakStatement):
            if node.goto:
                raise UnsupportedJavaError("Labeled break requires a label-aware control model.")
            state.trace.append("break")
            raise _Break
        if isinstance(node, javalang.tree.ContinueStatement):
            if node.goto:
                raise UnsupportedJavaError("Labeled continue requires a label-aware control model.")
            state.trace.append("continue")
            raise _Continue
        if isinstance(node, javalang.tree.ThrowStatement):
            if not isinstance(node.expression, javalang.tree.ClassCreator):
                raise UnsupportedJavaError("Only explicit exception construction is supported.")
            kind = type_to_string(node.expression.type)
            if kind not in {
                "ArithmeticException",
                "IllegalArgumentException",
                "IllegalStateException",
                "RuntimeException",
            }:
                raise UnsupportedJavaError(f"Unsupported exception type: {kind}")
            if any(
                not isinstance(arg, javalang.tree.Literal) or not arg.value.startswith('"')
                for arg in node.expression.arguments
            ):
                raise UnsupportedJavaError("Exception messages must be string literals.")
            state.exception = "java.lang." + kind
            state.trace.append(state.exception)
            raise _Return
        if isinstance(node, javalang.tree.SwitchStatement):
            self._switch(node, state)
            return
        if type(node) is javalang.tree.Statement:
            return
        raise UnsupportedJavaError(f"Unsupported statement in concolic executor: {type(node).__name__}")

    def _statement_expression(self, expression: Any, state: ConcolicExecution) -> None:
        if isinstance(expression, javalang.tree.Assignment):
            if not isinstance(expression.expressionl, javalang.tree.MemberReference):
                raise UnsupportedJavaError("Only scalar variable assignment is supported")
            name = expression.expressionl.member
            if expression.expressionl.qualifier or expression.expressionl.selectors:
                raise UnsupportedJavaError("Field and array assignments require a heap model.")
            if expression.type == "=":
                sym, con = self._evaluate(expression.value, state)
            else:
                operator = expression.type[:-1]
                binary = javalang.tree.BinaryOperation(
                    operator=operator, operandl=expression.expressionl, operandr=expression.value
                )
                sym, con = self._evaluate(binary, state)
            self._assign(name, sym, con, state)
            state.trace.append(f"assign {expression_source(expression)}")
            return
        if isinstance(expression, javalang.tree.MemberReference):
            operators = (expression.prefix_operators or []) + (expression.postfix_operators or [])
            if any(op in {"++", "--"} for op in operators):
                delta = -1 if "--" in operators else 1
                name = expression.member
                started = perf_counter_ns()
                updated = state.symbolic_env[name] + delta
                state.symbolic_ns += perf_counter_ns() - started
                self._assign(name, updated, state.concrete_env[name] + delta, state)
                state.trace.append(f"assign {expression_source(expression)}")
                return
        if isinstance(expression, javalang.tree.MethodInvocation):
            if expression.qualifier in {"System.out", "System.err"} and expression.member in {
                "print",
                "println",
            }:
                for arg in expression.arguments:
                    self._print_argument(arg, state)
                state.trace.append("identity " + expression_source(expression))
                return
        self._evaluate(expression, state)
        state.trace.append("identity " + expression_source(expression))

    @staticmethod
    def _print_text(node):
        if any(
            getattr(node, name, None) for name in ("prefix_operators", "postfix_operators", "selectors")
        ):
            return False
        if isinstance(node, javalang.tree.Literal):
            return node.value.startswith('"')
        return (
            isinstance(node, javalang.tree.BinaryOperation)
            and node.operator == "+"
            and (
                ConcolicExecutor._print_text(node.operandl)
                or ConcolicExecutor._print_text(node.operandr)
            )
        )

    def _print_argument(self, node, state):
        if not self._print_text(node):
            self._evaluate(node, state)
        elif isinstance(node, javalang.tree.BinaryOperation):
            self._print_argument(node.operandl, state)
            self._print_argument(node.operandr, state)

    def _sum_loop(self, node, state):
        if node not in self.loop_plans:
            self.loop_plans[node] = recognize(node, allow_inclusive=True) or invariant_sum.plan(node)
        loop = self.loop_plans[node]
        if loop is None:
            return False
        if isinstance(loop, invariant_sum.InvariantUpdate):
            return invariant_sum.apply(loop, state, self._record_condition, perf_counter_ns)
        names = {loop.index, *(name for name, _, _ in loop.effects)}
        if isinstance(loop.bound, str):
            names.add(loop.bound)
        if any(state.variable_types.get(n) != "int" or n not in state.symbolic_env for n in names):
            return False
        con = state.concrete_env
        sym = state.symbolic_env
        start, stop = con[loop.index], con.get(loop.bound, loop.bound)
        sym_start, sym_stop = sym[loop.index], sym.get(loop.bound, loop.bound)
        if loop.inclusive:
            extreme = (1 << 31) - 1 if loop.ascending else -(1 << 31)
            if stop == extreme:
                return False
            step = 1 if loop.ascending else -1
            stop += step
            started = perf_counter_ns()
            self._record_condition(sym_stop != extreme, True, state)
            sym_stop = sym_stop + step
            state.symbolic_ns += perf_counter_ns() - started
        entered = start < stop if loop.ascending else start > stop
        started = perf_counter_ns()
        predicate = sym_start < sym_stop if loop.ascending else sym_start > sym_stop
        self._record_condition(predicate, entered, state)
        if entered:
            sym.update(totals(loop, sym_start, sym_stop, sym))
            sym[loop.index] = sym_stop
        state.symbolic_ns += perf_counter_ns() - started
        if entered:
            con.update(totals(loop, start, stop, con))
            con[loop.index] = stop
        state.summarized_loops += 1
        state.trace.append(
            f"exact additive loop summary: {abs(stop - start) if entered else 0} iterations"
        )
        return True

    def _while(self, condition: Any, body: Any, state: ConcolicExecution) -> None:
        while True:
            sym, con = self._evaluate(condition, state)
            decision = bool(con)
            self._branch(sym, decision, state)
            state.trace.append(f"while {expression_source(condition)} -> {str(decision).lower()}")
            if not decision:
                return
            self._bounded_iteration(state)
            try:
                self._body(body, state)
            except _Continue:
                continue
            except _Break:
                return

    def _for(self, node: Any, state: ConcolicExecution) -> None:
        control = node.control
        if isinstance(control, javalang.tree.EnhancedForControl):
            raise UnsupportedJavaError("Enhanced for loops are not supported by the scalar executor")
        initializers = (
            [control.init]
            if isinstance(control.init, javalang.tree.VariableDeclaration)
            else (control.init or [])
        )
        for init in initializers:
            if isinstance(init, javalang.tree.VariableDeclaration):
                kind = type_to_string(init.type)
                for declarator in init.declarators:
                    state.variable_types[declarator.name] = kind
                    sym, con = (
                        self._evaluate(declarator.initializer, state)
                        if declarator.initializer
                        else (self._default(kind), self._default(kind))
                    )
                    self._assign(declarator.name, sym, con, state)
            else:
                self._statement_expression(init, state)
        if self._sum_loop(node, state):
            return
        while True:
            if control.condition is not None:
                sym, con = self._evaluate(control.condition, state)
                decision = bool(con)
                self._branch(sym, decision, state)
                state.trace.append(
                    f"for {expression_source(control.condition)} -> {str(decision).lower()}"
                )
                if not decision:
                    return
            self._bounded_iteration(state)
            try:
                self._body(node.body, state)
            except _Continue:
                pass
            except _Break:
                return
            for update in control.update or []:
                self._statement_expression(update, state)

    def _switch(self, node: Any, state: ConcolicExecution) -> None:
        selector_sym, selector_con = self._evaluate(node.expression, state)
        selected = None
        default_case = None
        for case in node.cases:
            if not case.case:
                default_case = case
                continue
            for label in case.case:
                label_sym, label_con = self._evaluate(label, state)
                decision = selector_con == label_con
                started = perf_counter_ns()
                self._record_condition(selector_sym == label_sym, decision, state)
                state.symbolic_ns += perf_counter_ns() - started
                if decision:
                    selected = case
                    break
            if selected is not None:
                break
        if selected is None:
            selected = default_case
        state.trace.append(f"switch {expression_source(node.expression)}")
        if selected is not None:
            try:
                start = next(i for i, case in enumerate(node.cases) if case is selected)
                for case in node.cases[start:]:
                    self._statements(case.statements, state)
            except _Break:
                pass

    def _bounded_iteration(self, state: ConcolicExecution) -> None:
        state.loop_iterations += 1
        if state.loop_iterations > self.spec.config.max_loop_iterations:
            state.truncated = True
            raise _BoundReached

    def _assign(self, name: str, symbolic: Any, concrete: Any, state: ConcolicExecution) -> None:
        kind = normalize_type(state.variable_types.get(name, "int"))
        started = perf_counter_ns()
        state.symbolic_env[name] = cast_value(kind, symbolic)
        state.symbolic_ns += perf_counter_ns() - started
        state.concrete_env[name] = cast_value(kind, concrete)

    @staticmethod
    def _default(kind: str) -> Any:
        kind = normalize_type(kind)
        if kind == "boolean":
            return False
        if kind in {"float", "double"}:
            return 0.0
        return 0

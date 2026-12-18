from __future__ import annotations

from functools import cached_property
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

import javalang

from .expression import (
    ExpressionEngine,
    collect_uses,
    domain_constraint,
    make_symbol,
    parse_expression,
)
from .java_frontend import JavaEmitter, JavaProgram, switch_suffix
from .models import FSFSpec, FunctionalScenario
from .pdg import PDGBuilder
from .pruning import BranchPruner
from .affine_guards import scalar_dispatch
from .immutable_loop import immutable_outer_guards
from .interval_pruning import IntervalDispatch
from .decision_tree import ReturnTree, forced_guard_path
from .finite_loop import bounded_loop_return
from .ternary_return import specialize_ternary
from .support import support_issues
from .switch_return import finite_switch_return
from .scalar_residual import scalar_residual
from .signed_guard_return import signed_guard_return
from .linear_declarations import LinearDeclarations
from .java_parser import parse_compilation_unit, walk_nodes


@dataclass(slots=True)
class ProgramMetrics:
    loc: int
    executable_statements: int
    cyclomatic_complexity: int

    def as_dict(self) -> dict[str, int]:
        return {
            "loc": self.loc,
            "executable_statements": self.executable_statements,
            "cyclomatic_complexity": self.cyclomatic_complexity,
        }


@dataclass(slots=True)
class SliceResult:
    scenario_id: str
    source: str
    output_path: Path | None
    kept_node_ids: set[int]
    removed_node_ids: set[int]
    pruned_branches: dict[int, bool | int]
    original_metrics: ProgramMetrics
    slice_metrics: ProgramMetrics
    compile_ok: bool | None = None
    compile_message: str = ""
    warnings: list[str] = field(default_factory=list)
    core_node_ids: set[int] = field(default_factory=set)
    pruning_proofs: list[dict] = field(default_factory=list)
    elapsed_ms: float = 0.0


class FSFGuidedSlicer:
    def __init__(
        self, program: JavaProgram, spec: FSFSpec, *, preserve_structure=False, clocks=None
    ) -> None:
        self.clocks = clocks
        self.preserve_structure = preserve_structure
        self.program = program
        self.spec = spec
        output_sources = {
            name: variable.source or ("return" if name == "return_value" else name)
            for name, variable in spec.outputs.items()
        }
        self.support_issues = support_issues(program)
        self.observable_sources = output_sources
        self.original_metrics = metrics_for_source(
            program.source,
            program.method_name,
            tree=program.tree,
            tokens=program.tokens,
            method=program.method,
        )
        body = program.method.body or []
        simple_outputs = output_sources.get("return_value") == "return" and set(
            output_sources.values()
        ) <= {"return", "exception"}
        self.direct_return = (
            not self.support_issues
            and len(body) == 1
            and isinstance(body[0], javalang.tree.ReturnStatement)
            and simple_outputs
        )
        self.backward_cache = {}
        self.forward_cache = {}
        self.emission_cache = {}
        self.preservation_seeds = set()
        self.declarations = {}
        self.return_tree = None
        if (
            not self.support_issues
            and simple_outputs
            and (not self.direct_return or program.return_type == "boolean")
            and any(
                v.type in {"int", "long", "byte", "char", "short"} for v in spec.inputs.values()
            )
        ):
            self.return_tree = ReturnTree.from_program(program)
        if self.direct_return:
            self.direct_inputs = {name: i for i, name in enumerate(program.parameters, start=1)}
            self.direct_uses = collect_uses(body[0].expression)
            self.statement_ids = {len(self.direct_inputs) + 1}
            self.has_branch = False
            return
        self.graph_ready = False
        self.linear = (
            LinearDeclarations.from_program(program)
            if not self.support_issues and simple_outputs
            else None
        )
        if self.linear is not None:
            self.statement_ids = set(self.linear.ids.values())
            self.has_branch = self.has_loop = False
        elif self.return_tree is None:
            self._prepare_graph()
        else:
            self.statement_ids = set(self.return_tree.ids.values())
            self.has_branch = True
            self.has_loop = False

    def _prepare_graph(self):
        if self.graph_ready:
            return
        self.graph_ready = True
        self.statement_ids = (
            {i for i, n in self.pdg.nodes.items() if not n.pseudo} if self.pdg else set()
        )
        self.has_branch = self.has_loop = False
        if self.pdg is not None:
            loops = (
                javalang.tree.ForStatement,
                javalang.tree.WhileStatement,
                javalang.tree.DoStatement,
            )
            for node_id, node in self.pdg.nodes.items():
                if isinstance(node.ast, loops):
                    self.has_loop = self.has_branch = True
                elif isinstance(
                    node.ast, (javalang.tree.IfStatement, javalang.tree.SwitchStatement)
                ):
                    self.has_branch = True
                if isinstance(node.ast, javalang.tree.LocalVariableDeclaration):
                    for name in node.defs:
                        self.declarations.setdefault(name, set()).add(node_id)
                if self._must_preserve(node.ast):
                    self.preservation_seeds.add(node_id)

    @cached_property
    def pdg(self):
        if self.support_issues:
            return None
        try:
            builder = PDGBuilder(self.program, self.observable_sources)
            start = time.perf_counter_ns()
            try:
                return builder.build()
            finally:
                if self.clocks is not None:
                    self.clocks["pdg_ms"] += (time.perf_counter_ns() - start) / 1e6
                    self.clocks["pdg_calls"] += 1
        except Exception as exc:
            self.support_issues.append(f"Conservative source retention: {exc}")
            return None

    @cached_property
    def boolean_table(self):
        from .boolean_table import BooleanTable

        return BooleanTable.from_program(self.program)

    @cached_property
    def interval_dispatch(self):
        self.modified_names = BranchPruner.modified(self.program.method)
        return IntervalDispatch(self.program, self.spec, self.modified_names)

    @cached_property
    def symbols(self):
        return {
            name: make_symbol(name, variable.type) for name, variable in self.spec.inputs.items()
        }

    @cached_property
    def domain(self):
        return domain_constraint(self.symbols, self.spec.inputs, self.spec.config)

    @cached_property
    def engine(self):
        return ExpressionEngine(
            {name: variable.type for name, variable in self.spec.inputs.items()}
        )

    @staticmethod
    def _must_preserve(ast):
        if ast is None:
            return False
        if isinstance(
            ast,
            (
                javalang.tree.ReturnStatement,
                javalang.tree.ThrowStatement,
                javalang.tree.BreakStatement,
                javalang.tree.ContinueStatement,
                javalang.tree.WhileStatement,
                javalang.tree.DoStatement,
                javalang.tree.ForStatement,
            ),
        ):
            return True
        if isinstance(ast, javalang.tree.StatementExpression) and isinstance(
            ast.expression, javalang.tree.MemberReference
        ):
            ref = ast.expression
            if not ref.qualifier and not ref.selectors:
                return False
        own = (
            ast.condition
            if isinstance(ast, javalang.tree.IfStatement)
            else ast.expression
            if isinstance(ast, javalang.tree.SwitchStatement)
            else ast
        )
        for child in walk_nodes(own):
            if isinstance(child, (javalang.tree.MethodInvocation, javalang.tree.ClassCreator)):
                return True
            if isinstance(child, javalang.tree.Assignment):
                if (
                    not isinstance(ast, javalang.tree.StatementExpression)
                    or child is not ast.expression
                    or getattr(child.expressionl, "qualifier", None)
                    or getattr(child.expressionl, "selectors", None)
                    or child.type in {"/=", "%="}
                ):
                    return True
            if isinstance(child, javalang.tree.BinaryOperation) and child.operator in {"/", "%"}:
                return True
            if getattr(child, "selectors", None) or any(
                op in {"++", "--"}
                for op in (getattr(child, "prefix_operators", None) or [])
                + (getattr(child, "postfix_operators", None) or [])
            ):
                return True
        return False

    def _emission_set(self, export_key, backward):
        if export_key not in self.emission_cache:
            closure = self.pdg.backward_slice(backward | self.preservation_seeds)
            while True:
                declarations = {
                    d
                    for i in closure
                    for name in self.pdg.nodes[i].uses | self.pdg.nodes[i].defs
                    for d in self.declarations.get(name, ())
                }
                if declarations <= closure:
                    break
                closure = self.pdg.backward_slice(closure | declarations)
            self.emission_cache[export_key] = {i for i in closure if not self.pdg.nodes[i].pseudo}
        return self.emission_cache[export_key]

    def _linear_residual(self, kept, decisions, outputs):
        if any(self.observable_sources[name] not in {"return", "exception"} for name in outputs):
            return None
        ordered = []
        declared = set(self.program.parameters)
        pending = list(reversed(self.program.method.body or []))
        while pending:
            node = pending.pop()
            if node is None:
                continue
            if isinstance(node, javalang.tree.BlockStatement):
                pending.extend(reversed(node.statements))
                continue
            node_id = self.pdg.node_ids[id(node)]
            decision = decisions.get(id(node))
            if isinstance(node, javalang.tree.IfStatement) and decision is not None:
                pending.append(node.then_statement if decision else node.else_statement)
            elif isinstance(node, javalang.tree.SwitchStatement) and decision is not None:
                pending.extend(reversed(switch_suffix(node, decision)))
            elif node_id not in kept:
                continue
            elif isinstance(node, javalang.tree.WhileStatement) and decision is False:
                continue
            elif (
                isinstance(node, javalang.tree.ForStatement)
                and decision is False
                and not node.control.init
            ):
                continue
            elif isinstance(node, (javalang.tree.ReturnStatement, javalang.tree.ThrowStatement)):
                ordered.append(node)
                break
            elif isinstance(node, javalang.tree.LocalVariableDeclaration):
                names = self.pdg.nodes[node_id].defs
                if declared & names:
                    return None
                declared.update(names)
                ordered.append(node)
            elif isinstance(node, (javalang.tree.StatementExpression, javalang.tree.IfStatement)):
                ordered.append(node)
            else:
                return None
        return self._remove_dead_linear_stores(ordered)

    def _remove_dead_linear_stores(self, statements):
        live, referenced = set(), set()
        retained = []
        for statement in reversed(statements):
            if isinstance(statement, javalang.tree.IfStatement):
                from .residual import dead_conditional_writes

                writes = dead_conditional_writes(
                    statement, self.declarations.keys() | self.program.parameters.keys()
                )
                if writes is not None and live.isdisjoint(writes):
                    continue
                return None
            if isinstance(statement, javalang.tree.ReturnStatement):
                retained.append(statement)
                uses = collect_uses(statement.expression)
                live.update(uses)
                referenced.update(uses)
                continue
            node_id = self.pdg.node_ids[id(statement)]
            node = self.pdg.nodes[node_id]
            declaration_required = (
                isinstance(statement, javalang.tree.LocalVariableDeclaration)
                and node.defs & referenced
            )
            if (
                node.defs
                and not node.defs & live
                and not declaration_required
                and node_id not in self.preservation_seeds
            ):
                continue
            retained.append(statement)
            live.difference_update(node.defs)
            live.update(node.uses)
            referenced.update(node.uses | node.defs)
        return list(reversed(retained))

    def slice(
        self, scenario: FunctionalScenario, output_dir: str | Path | None = None
    ) -> SliceResult:
        started = time.perf_counter()
        if self.return_tree is not None:
            fast = self.return_tree.specialize(scenario)
            if fast is not None:
                statement, origins, choices, proof = fast
                tree = self.return_tree
                emitter = JavaEmitter(self.program, node_ids=tree.ids)
                source = emitter.emit([statement], {id(statement): origins})
                kept = emitter.emitted_ids
                result = SliceResult(
                    scenario.id,
                    source,
                    None,
                    kept,
                    set(tree.ids.values()) - kept,
                    choices,
                    self.original_metrics,
                    self._emitted_metrics(source, emitter),
                    core_node_ids=tree.core(self._scenario_inputs(scenario)),
                    pruning_proofs=proof,
                )
                self._write(result, output_dir)
                result.elapsed_ms = (time.perf_counter() - started) * 1000
                return result
        if self.direct_return:
            relevant = self.direct_uses & self._scenario_inputs(scenario)
            core = {self.direct_inputs[n] for n in relevant if n in self.direct_inputs}
            if core:
                core.update(self.statement_ids)
            original = self.program.method.body[0]
            source, metrics, proofs = self.program.source, self.original_metrics, []
            if isinstance(
                original.expression, javalang.tree.TernaryExpression
            ) and self.program.parameters == {n: v.type for n, v in self.spec.inputs.items()}:
                specialized = specialize_ternary(self.program, original.expression, scenario)
                if specialized is not None:
                    statement, proof = specialized
                    emitter = JavaEmitter(
                        self.program, node_ids={id(original): next(iter(self.statement_ids))}
                    )
                    source = emitter.emit([statement], {id(statement): {id(original)}})
                    metrics = self._emitted_metrics(source, emitter)
                    proofs = [proof]
            result = SliceResult(
                scenario.id,
                source,
                None,
                set(self.statement_ids),
                set(),
                {},
                self.original_metrics,
                metrics,
                core_node_ids=core,
                pruning_proofs=proofs,
            )
            self._write(result, output_dir)
            result.elapsed_ms = (time.perf_counter() - started) * 1000
            return result
        if self.linear is not None:
            linear = self.linear
            nodes, provenance, core, changed = linear.residual(self._scenario_inputs(scenario))
            if changed:
                emitter = JavaEmitter(self.program, node_ids=linear.ids)
                source = emitter.emit(nodes, provenance)
                kept = emitter.emitted_ids
                metrics = self._emitted_metrics(source, emitter)
            else:
                source, kept, metrics = (
                    self.program.source,
                    self.statement_ids,
                    self.original_metrics,
                )
            result = SliceResult(
                scenario.id,
                source,
                None,
                kept,
                self.statement_ids - kept,
                {},
                self.original_metrics,
                metrics,
                core_node_ids=core,
            )
            self._write(result, output_dir)
            result.elapsed_ms = (time.perf_counter() - started) * 1000
            return result
        self._prepare_graph()
        if self.pdg is None:
            result = SliceResult(
                scenario.id,
                self.program.source,
                None,
                set(),
                set(),
                {},
                self.original_metrics,
                self.original_metrics,
                warnings=list(self.support_issues),
            )
            self._write(result, output_dir)
            return result
        input_vars = self._scenario_inputs(scenario)
        output_vars = self._scenario_outputs(scenario)
        forward_starts = {
            self.pdg.parameter_nodes[name]
            for name in input_vars
            if name in self.pdg.parameter_nodes
        }
        export_starts: set[int] = set()
        for name in output_vars:
            export_starts |= self.pdg.export_nodes.get(name, set())
        if not export_starts:
            export_starts |= self.pdg.export_nodes.get("return_value", set())
        inputs_key = frozenset(forward_starts)
        if inputs_key not in self.forward_cache:
            self.forward_cache[inputs_key] = self.pdg.forward_slice(forward_starts)
        forward = self.forward_cache[inputs_key]
        key = frozenset(export_starts)
        if key not in self.backward_cache:
            self.backward_cache[key] = self.pdg.backward_slice(export_starts)
        backward = self.backward_cache[key]
        core = forward & backward
        emitted_ids = self._emission_set(key, backward)
        pruned, proofs, warnings = {}, [], []
        constant = None
        if (
            self.has_branch
            and self.observable_sources.get("return_value") == "return"
            and all(self.observable_sources[n] in {"return", "exception"} for n in output_vars)
        ):
            constant = finite_switch_return(self.program, scenario)
            if constant is None and not self.has_loop:
                if not self.preserve_structure:
                    constant = signed_guard_return(
                        self.program, self.spec, scenario, self.pdg.node_ids
                    )
                if constant is None:
                    constant = scalar_residual(self.program, scenario)
        if (
            constant is None
            and self.has_branch
            and self.boolean_table is not None
            and all(self.observable_sources[n] in {"return", "exception"} for n in output_vars)
        ):
            constant = self.boolean_table.constant_return(scenario)
        if (
            constant is None
            and self.has_loop
            and self.observable_sources.get("return_value") == "return"
            and all(self.observable_sources[n] in {"return", "exception"} for n in output_vars)
        ):
            from .loop_return import loop_return
            from .char_scan import scan
            from .rectangular_sum import rectangular_sum
            from .repeated_addition import repeated_addition
            from .bit_scan import bit_scan
            from .progression import progression

            for summarize in (progression, repeated_addition, rectangular_sum, bit_scan, scan):
                args = self.program, self.spec, scenario, self.pdg.node_ids
                if self.preserve_structure and summarize is rectangular_sum:
                    constant = rectangular_sum(*args, retain_rows=True)
                else:
                    constant = summarize(*args)
                if (
                    self.preserve_structure
                    and constant is not None
                    and summarize in (progression, bit_scan)
                    and not isinstance(constant[0][0].expression, javalang.tree.Literal)
                ):
                    constant = None
                if constant is not None:
                    break
            if constant is None:
                constant = loop_return(self.program, scenario, self.pdg.node_ids)
            if constant is None:
                constant = bounded_loop_return(self.program, self.spec, scenario, self.pdg.node_ids)
        if self.has_branch and constant is None:
            scalar = (
                scalar_dispatch(self.program, self.spec, scenario) if not self.has_loop else None
            )
            if scalar is not None:
                pruned, proofs = scalar
                removable = set()
            elif (dispatch := self.interval_dispatch.run(scenario)) is not None:
                pruned, proofs = dispatch
                removable = self.interval_dispatch.removable_loop_initializers
            elif (native := forced_guard_path(self.program, scenario)) is not None:
                pruned, proofs = native
                removable = set()
            elif (
                self.has_loop
                and (
                    outer := immutable_outer_guards(
                        self.program, self.spec, self.pdg.nodes, self.modified_names, scenario
                    )
                )
                is not None
            ):
                pruned, proofs = outer
                removable = set()
            else:
                pruner = BranchPruner(self.spec, self.symbols, self.domain)
                testing = self.engine.evaluate(
                    parse_expression(scenario.testing_condition), self.symbols
                )
                pruned = pruner.run(self.program.method.body or [], testing)
                proofs = pruner.proofs
                if pruner.unknown_checks:
                    warnings.append(
                        f"Kept unresolved control flow after {pruner.unknown_checks} inconclusive pruning queries."
                    )
                removable = pruner.removable_loop_initializers
            discardable = {self.pdg.node_ids[n] for n in removable}
            emitted_ids = emitted_ids - (discardable - export_starts)
        emitter = JavaEmitter(self.program, emitted_ids, self.pdg.node_ids, pruned)
        try:
            if constant is not None:
                statements, provenance, certificate = constant
                source = emitter.emit(statements, provenance)
                emitted_ids = emitter.emitted_ids
                proofs = [certificate]
            elif not pruned and emitted_ids == self.statement_ids:
                source = self.program.source
            else:
                linear = self._linear_residual(emitted_ids, pruned, output_vars) if pruned else None
                provenance = None
                if linear is not None:
                    from .residual import forward_return_temporaries

                    linear, provenance = forward_return_temporaries(linear, self.program)
                    if provenance:
                        linear = self._remove_dead_linear_stores(linear)
                source = emitter.emit(linear, provenance)
                emitted_ids = emitter.emitted_ids
        except Exception as exc:
            source = self.program.source
            pruned, proofs = {}, []
            emitted_ids = {i for i, n in self.pdg.nodes.items() if not n.pseudo}
            warnings.append(
                f"Original source retained because reconstruction was unavailable: {exc}"
            )
        output_path = None
        if output_dir is not None:
            scenario_folder = Path(output_dir) / scenario.id
            scenario_folder.mkdir(parents=True, exist_ok=True)
            output_path = scenario_folder / f"{self.program.class_name}.java"
            output_path.write_text(source, encoding="utf-8")
        original = self.original_metrics
        sliced = (
            original if source == self.program.source else self._emitted_metrics(source, emitter)
        )
        all_emitted = self.statement_ids
        return SliceResult(
            scenario_id=scenario.id,
            source=source,
            output_path=output_path,
            kept_node_ids=emitted_ids,
            removed_node_ids=all_emitted - emitted_ids,
            pruned_branches=pruned,
            original_metrics=original,
            slice_metrics=sliced,
            core_node_ids=core,
            pruning_proofs=proofs,
            elapsed_ms=(time.perf_counter() - started) * 1000,
            warnings=warnings,
        )

    def _emitted_metrics(self, source, emitter):
        metrics = getattr(emitter, "linear_metrics", None)
        if metrics is not None:
            return ProgramMetrics(*metrics)
        return metrics_for_source(source, self.program.method_name)

    def _write(self, result, output_dir):
        if output_dir is not None:
            folder = Path(output_dir) / result.scenario_id
            folder.mkdir(parents=True, exist_ok=True)
            result.output_path = folder / f"{self.program.class_name}.java"
            result.output_path.write_text(result.source, encoding="utf-8")

    def _scenario_inputs(self, scenario: FunctionalScenario) -> set[str]:
        from .expression import expression_variables

        return (
            expression_variables(scenario.testing_condition)
            | expression_variables(scenario.defining_condition)
        ) & set(self.spec.inputs)

    def _scenario_outputs(self, scenario: FunctionalScenario) -> set[str]:
        from .expression import expression_variables

        return expression_variables(scenario.defining_condition) & set(self.spec.outputs)


def compile_slice(result: SliceResult, javac: str = "javac") -> SliceResult:
    if result.output_path is None:
        result.compile_ok = None
        result.compile_message = "Slice was not written to disk."
        return result
    try:
        process = subprocess.run(
            [
                javac,
                "-proc:none",
                "-encoding",
                "UTF-8",
                "-d",
                str(result.output_path.parent),
                str(result.output_path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        result.compile_ok = process.returncode == 0
        result.compile_message = (process.stdout + process.stderr).strip()
    except Exception as exc:
        result.compile_ok = False
        result.compile_message = str(exc)
    return result


def metrics_for_source(
    source: str, method_name: str | None = None, *, tree=None, tokens=None, method=None
) -> ProgramMetrics:
    try:
        if tokens is None:
            tokens = list(javalang.tokenizer.tokenize(source))
        loc = len({token.position.line for token in tokens})
    except Exception:
        loc = sum(bool(line.strip()) for line in source.splitlines())
    try:
        if method is None:
            if tree is None:
                tree = parse_compilation_unit(source, tokens=tokens)
            methods = [method for _, method in tree.filter(javalang.tree.MethodDeclaration)]
            if method_name:
                methods = [method for method in methods if method.name == method_name] or methods
            method = methods[0]
        statements = 0
        complexity = 1
        branch_types = (
            javalang.tree.IfStatement,
            javalang.tree.WhileStatement,
            javalang.tree.DoStatement,
            javalang.tree.ForStatement,
            javalang.tree.CatchClause,
        )
        executable_types = (
            javalang.tree.LocalVariableDeclaration,
            javalang.tree.StatementExpression,
            javalang.tree.ReturnStatement,
            javalang.tree.ThrowStatement,
            javalang.tree.BreakStatement,
            javalang.tree.ContinueStatement,
        )
        for node in walk_nodes(method):
            if isinstance(node, executable_types):
                statements += 1
            if isinstance(node, branch_types):
                complexity += 1
            if isinstance(node, javalang.tree.BinaryOperation) and node.operator in {"&&", "||"}:
                complexity += 1
            if isinstance(node, javalang.tree.SwitchStatementCase) and node.case:
                complexity += 1
        return ProgramMetrics(loc, statements, complexity)
    except Exception:
        return ProgramMetrics(loc, 0, 0)

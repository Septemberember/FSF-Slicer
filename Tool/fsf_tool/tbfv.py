from __future__ import annotations
from functools import cached_property
from itertools import product
import time
import z3
from .bounded_kernel import verify_bounded_kernel
from .bit_proof import verify_bits
from .small_grid import verify_small_grid

from .executor import ConcolicExecutor
from .expression import (
    ExpressionEngine,
    domain_constraint,
    make_symbol,
    model_as_dict,
    model_value,
    parse_expression,
    z3_text,
    expression_variables,
    output_constraint,
)
from .java_frontend import JavaProgram
from .models import FSFSpec, FunctionalScenario, Judgment, PathRecord, ScenarioResult, TYPE_LIMITS
from .support import support_issues
from .guard_proof import verify_guard_path
from .isqrt_proof import verify_isqrt


MAX_ENUMERATED_OUTPUTS = 256


def _uses_output(term, symbols):
    seen = set()
    stack = [term]
    while stack:
        node = stack.pop()
        if node.get_id() in seen:
            continue
        seen.add(node.get_id())
        if node in symbols or not z3.is_app(node):
            return True
        stack.extend(node.children())
    return False


def exists(symbols, formula):
    return z3.Exists(symbols, formula) if symbols else formula


def inconclusive(scenario_id, reason):
    return ScenarioResult(
        scenario_id,
        Judgment("inconclusive", reason),
        Judgment("inconclusive", reason),
        "unknown",
        [],
        [reason],
    )


class TBFVEngine:
    def __init__(self, program: JavaProgram, spec: FSFSpec):
        self.program, self.spec = program, spec
        self.types = {n: v.type for n, v in {**spec.inputs, **spec.outputs}.items()}
        self.solver_ns = 0
        self.budget_exhausted = False

    @cached_property
    def input_symbols(self):
        return {n: make_symbol(n, v.type) for n, v in self.spec.inputs.items()}

    @cached_property
    def output_symbols(self):
        return {n: make_symbol(n, v.type) for n, v in self.spec.outputs.items()}

    @cached_property
    def domain(self):
        return domain_constraint(self.input_symbols, self.spec.inputs, self.spec.config)

    @cached_property
    def executor(self):
        return ConcolicExecutor(self.program, self.spec, self.input_symbols)

    def verify(self, scenario: FunctionalScenario):
        started = time.perf_counter_ns()
        self.solver_ns = 0
        self.budget_exhausted = False
        dynamic_ns = derivation_ns = 0
        issues = support_issues(self.program)
        if issues:
            return inconclusive(scenario.id, "; ".join(issues))
        for proof in (verify_bounded_kernel, verify_bits, verify_small_grid):
            finite = proof(self, scenario, started)
            if finite is not None:
                return finite
        from .direct_verifier import verify_literal_return

        literal = verify_literal_return(self, scenario, started)
        if literal is not None:
            return literal
        engine = ExpressionEngine(self.types)
        try:
            testing = engine.evaluate_text(scenario.testing_condition, self.input_symbols)
            defined = parse_expression(scenario.defining_condition)
            output_names = expression_variables(defined) & set(self.spec.outputs)
        except Exception as exc:
            return inconclusive(scenario.id, f"Invalid or unsupported specification: {exc}")
        region = verify_isqrt(self, scenario, started)
        if region is not None:
            return region
        single_path = verify_guard_path(
            self, scenario, testing, defined, output_names, engine.guards, started
        )
        if single_path is not None:
            return single_path
        from .direct_verifier import verify_direct_return

        direct = verify_direct_return(
            self, scenario, testing, defined, output_names, engine.guards, started
        )
        if direct is not None:
            return direct
        paths, completed, warnings = [], [], []
        generation_checks = 0
        generator = self._solver()
        generator.add(self.domain, testing, *engine.guards)
        seen = set()
        exhausted = False
        for index in range(1, self.spec.config.max_paths + 1):
            generation_checks += 1
            check = self._check(generator)
            if check == z3.unsat:
                exhausted = True
                break
            if check == z3.unknown:
                warnings.append("TEST_GENERATION_UNKNOWN: " + generator.reason_unknown())
                break
            test = model_as_dict(generator.model(), self.input_symbols, self.spec.inputs)
            run_started = time.perf_counter_ns()
            execution = self.executor.execute(test)
            summary_started = time.perf_counter_ns()
            dynamic_ns += summary_started - run_started - execution.symbolic_ns
            derivation_ns += execution.symbolic_ns
            if execution.summarized_loops and not any(
                w.startswith("EXACT_LOOP_SUMMARY") for w in warnings
            ):
                warnings.append(
                    "EXACT_LOOP_SUMMARY: path records denote control regions; certified unit-stride loops use closed-form Java int updates. Loop iteration counters count unrolled steps."
                )
            condition = z3.simplify(execution.path_condition)
            key = condition.get_id()
            derivation_ns += time.perf_counter_ns() - summary_started
            if key in seen:
                warnings.append("DUPLICATE_PATH: execution did not refine the input region.")
                break
            if not z3.is_true(generator.model().eval(condition, model_completion=True)):
                warnings.append(
                    "PATH_MODEL_MISMATCH: derived condition excludes the generating test."
                )
                break
            seen.add(key)
            generator.add(z3.Not(condition))
            summary_started = time.perf_counter_ns()
            path = PathRecord(
                index,
                test,
                condition,
                z3_text(condition),
                dict(execution.outputs),
                {n: z3_text(v) for n, v in execution.outputs.items()},
                list(execution.trace),
                execution.loop_iterations,
                execution.truncated,
                execution.exception,
            )
            derivation_ns += time.perf_counter_ns() - summary_started
            paths.append(path)
            if (
                not execution.truncated
                and not (execution.exception or "").startswith("unsupported:")
                and (execution.exception or output_names <= set(execution.outputs))
            ):
                completed.append(condition)
        if exhausted and len(completed) == len(paths) and not engine.guards:
            coverage_check = z3.unsat
        else:
            coverage_solver = self._solver()
            coverage_solver.add(self.domain, testing, z3.Not(z3.Or(*completed)))
            coverage_check = self._check(coverage_solver)
        full = coverage_check == z3.unsat
        coverage = "complete" if full else "unknown" if coverage_check == z3.unknown else "partial"
        if not full and len(paths) >= self.spec.config.max_paths:
            warnings.append(f"PATH_LIMIT: {self.spec.config.max_paths} paths.")
        if any(path.truncated for path in paths):
            warnings.append(
                f"LOOP_LIMIT: {self.spec.config.max_loop_iterations} total iterations per execution."
            )
        sound = self._soundness(scenario, defined, testing, paths, full, output_names)
        complete = self._completeness(
            scenario, defined, testing, paths, full, output_names, sound.status == "sound"
        )
        if self.budget_exhausted:
            warnings.append(
                f"SOLVER_BUDGET: {self.spec.config.solver_budget_ms} ms cumulative solver time. Unattempted queries return unknown."
            )
        return ScenarioResult(
            scenario.id,
            sound,
            complete,
            coverage,
            paths,
            warnings,
            (time.perf_counter_ns() - started) / 1e6,
            generation_checks,
            {
                "dynamic_execution": dynamic_ns / 1e6,
                "path_derivation": derivation_ns / 1e6,
                "smt_solving": self.solver_ns / 1e6,
            },
        )

    def _soundness(self, scenario, defining_ast, testing, paths, full, names):
        unresolved, usable = [], 0
        for path in paths:
            if path.truncated:
                continue
            if path.exception:
                if path.exception.startswith("unsupported:"):
                    unresolved.append(path.exception)
                    continue
                if not names <= set(path.outputs) or not any(
                    self.spec.outputs[n].source == "exception" for n in names
                ):
                    return Judgment(
                        "unsound",
                        "A scenario input raises an exception instead of producing the specified outputs.",
                        path.test_case,
                    )
            if not names <= set(path.outputs):
                unresolved.append("Configured outputs are unavailable at a normal exit.")
                continue
            usable += 1
            try:
                engine = ExpressionEngine(self.types)
                defining = engine.evaluate(
                    defining_ast, {**self.input_symbols, **{n: path.outputs[n] for n in names}}
                )
                outputs = {n: path.outputs[n] for n in names}
                bounds = output_constraint(outputs, self.spec.outputs)
                obligation = z3.simplify(z3.And(defining, bounds, *engine.guards))
                if z3.is_true(obligation):
                    continue
                solver = self._solver()
                solver.add(self.domain, testing, path.path_condition, z3.Not(obligation))
                check = self._check(solver)
                if check == z3.sat:
                    return Judgment(
                        "unsound",
                        "T and C_i does not imply D(f_i(x)/y) and the declared output bounds.",
                        model_as_dict(solver.model(), self.input_symbols, self.spec.inputs),
                    )
                if check == z3.unknown:
                    unresolved.append("SOUNDNESS_UNKNOWN: " + solver.reason_unknown())
            except Exception as exc:
                unresolved.append(f"Unsupported soundness obligation: {exc}")
        if unresolved:
            return Judgment("inconclusive", "; ".join(dict.fromkeys(unresolved)))
        if not usable:
            return Judgment("inconclusive", "No completed normal path establishes local soundness.")
        if full:
            return Judgment(
                "sound",
                "Every scenario input in the configured domain is covered, and every output satisfies D.",
            )
        return Judgment(
            "locally_sound",
            "D holds on completed explored paths; scenario input coverage is partial.",
        )

    def _completeness(self, scenario, defining_ast, testing, paths, full, names, sound=False):
        usable = [
            p
            for p in paths
            if not (p.exception or "").startswith("unsupported:")
            and not p.truncated
            and names <= set(p.outputs)
            and (not p.exception or any(self.spec.outputs[n].source == "exception" for n in names))
        ]
        try:
            engine = ExpressionEngine(self.types)
            defining = engine.evaluate(defining_ast, {**self.input_symbols, **self.output_symbols})
            inputs = list(self.input_symbols.values())
            symbols = {n: self.output_symbols[n] for n in names}
            if (
                full
                and sound
                and isinstance(defining, z3.AstRef)
                and (
                    self._functional_outputs(defining, set(symbols.values()))
                    or self._functional_outputs(z3.simplify(defining), set(symbols.values()))
                )
            ):
                return Judgment(
                    "complete",
                    "D fixes each output at its input and full-domain soundness proves that output is produced.",
                )
            desired_relation = z3.And(
                self.domain,
                testing,
                defining,
                output_constraint(symbols, self.spec.outputs),
                *engine.guards,
            )
            reached_relation = z3.Or(
                *[
                    z3.And(
                        self.domain,
                        testing,
                        p.path_condition,
                        *[symbols[n] == p.outputs[n] for n in names],
                    )
                    for p in usable
                ]
            )
            finite = self._finite_completeness(symbols, desired_relation, reached_relation, full)
            if finite is not None:
                return finite
            desired = exists(inputs, desired_relation)
            reached = exists(inputs, reached_relation)
            solver = self._solver(quantified=True)
            solver.add(desired, z3.Not(reached))
            check = self._check(solver)
            if check == z3.unsat:
                return Judgment(
                    "complete",
                    "Every output in exists x (domain and T and D) is reached on an explored path.",
                )
            if check == z3.unknown:
                return Judgment("inconclusive", "COMPLETENESS_UNKNOWN: " + solver.reason_unknown())
            counterexample = {
                n: model_value(solver.model(), s, self.spec.outputs[n].type)
                for n, s in symbols.items()
            }
            if full:
                return Judgment(
                    "incomplete",
                    "Full input coverage establishes that a specified output is unreachable.",
                    counterexample,
                )
            return Judgment(
                "inconclusive",
                "An output has not been reached, but incomplete input coverage cannot establish incompleteness.",
                counterexample,
            )
        except Exception as exc:
            return Judgment("inconclusive", f"Unsupported completeness obligation: {exc}")

    @staticmethod
    def _functional_outputs(defining, symbols):
        fixed = set()
        conjuncts = [defining]
        while conjuncts:
            term = conjuncts.pop()
            if z3.is_and(term):
                conjuncts.extend(term.children())
            elif z3.is_app_of(term, z3.Z3_OP_FPA_IS_NAN) and term.arg(0) in symbols:
                fixed.add(term.arg(0))
            elif z3.is_eq(term):
                left, right = term.children()
                for output, value in ((left, right), (right, left)):
                    if output in symbols and not _uses_output(value, symbols):
                        fixed.add(output)
        return bool(symbols) and fixed == symbols

    def _finite_completeness(self, symbols, desired, reached, full):
        names, domains, count = sorted(symbols), [], 1
        for name in names:
            spec = self.spec.outputs[name]
            if spec.type in {"boolean", "bool"}:
                domain = (False, True)
            else:
                limits = TYPE_LIMITS.get(spec.type)
                if limits is None:
                    return None
                low = limits[0] if spec.minimum is None else spec.minimum
                high = limits[1] if spec.maximum is None else spec.maximum
                count *= high - low + 1
                if count > MAX_ENUMERATED_OUTPUTS:
                    return None
                domain = range(low, high + 1)
            if spec.type in {"boolean", "bool"}:
                count *= 2
            if count > MAX_ENUMERATED_OUTPUTS:
                return None
            domains.append(domain)

        deadline = time.monotonic() + self.spec.config.solver_timeout_ms / 1000
        for values in product(*domains):
            substitutions = [
                (
                    symbols[name],
                    z3.BoolVal(value)
                    if z3.is_bool(symbols[name])
                    else z3.BitVecVal(value, symbols[name].size()),
                )
                for name, value in zip(names, values)
            ]
            for label, relation in [("specification", desired), ("reachability", reached)]:
                remaining = int((deadline - time.monotonic()) * 1000)
                if remaining <= 0:
                    return Judgment(
                        "inconclusive", "COMPLETENESS_UNKNOWN: finite output check timed out."
                    )
                query = z3.simplify(z3.substitute(relation, *substitutions))
                if z3.is_true(query):
                    check = z3.sat
                elif z3.is_false(query):
                    check = z3.unsat
                else:
                    solver = self._solver()
                    solver.set(timeout=remaining)
                    solver.add(query)
                    check = self._check(solver)
                    if check == z3.unknown:
                        return Judgment(
                            "inconclusive",
                            f"COMPLETENESS_UNKNOWN: {label}: " + solver.reason_unknown(),
                        )
                if label == "specification" and check == z3.unsat:
                    break
                if label == "reachability" and check == z3.unsat:
                    counterexample = dict(zip(names, values))
                    if full:
                        return Judgment(
                            "incomplete",
                            "Full input coverage establishes that a specified output is unreachable.",
                            counterexample,
                        )
                    return Judgment(
                        "inconclusive",
                        "An output has not been reached, but incomplete input coverage cannot establish incompleteness.",
                        counterexample,
                    )
        return Judgment(
            "complete",
            "Every output in the declared finite output domain allowed by exists x (domain and T and D) is reached on an explored path.",
        )

    def _check(self, solver):
        limit = self.spec.config.solver_budget_ms
        if limit and self.solver_ns >= limit * 1_000_000:
            self.budget_exhausted = True
            return z3.unknown
        started = time.perf_counter_ns()
        try:
            return solver.check()
        finally:
            self.solver_ns += time.perf_counter_ns() - started

    def _solver(self, *, quantified=False):
        solver = z3.Solver() if quantified else z3.SimpleSolver()
        solver.set(
            timeout=self.spec.config.solver_timeout_ms, random_seed=self.spec.config.random_seed
        )
        return solver

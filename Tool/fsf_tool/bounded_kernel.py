from __future__ import annotations

from dataclasses import dataclass
from math import prod
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from time import perf_counter_ns

from javalang import tree as jt
import z3

from .errors import FSFToolError
from .expression import effective_bounds, parse_expression, type_to_string, z3_text
from .executor import EXCEPTION_CODES
from .models import Judgment, PathRecord, ScenarioResult


class Outside(ValueError):
    pass


def require(ok):
    if not ok:
        raise Outside()


C_TYPE = {"boolean": "_Bool", "int": "int32_t", "long": "int64_t", "double": "double"}
INTEGRAL = ("int", "long")
HEADER = """
#include <limits.h>
#include <float.h>
#if !defined(__clang__) && !defined(__GNUC__)
#error "Requires a C compiler implementing -fwrapv."
#endif
_Static_assert(FLT_RADIX == 2 && DBL_MANT_DIG >= 32 && DBL_MAX_EXP >= 32, "int to double must be exact");
#include <stdint.h>
#include <stdio.h>
_Static_assert(CHAR_BIT == 8 && INT_MAX == INT32_MAX && LLONG_MAX == INT64_MAX, "unsupported ABI");
static int fault;
static uint64_t fuel;
static uint64_t trace;
static int exceeded;
static int mark(int decision) {
    if (trace >> 63) exceeded=1;
    trace=(trace << 1) | !!decision;
    return decision;
}
static int32_t abs32(int32_t x) { return x < 0 ? -x : x; }
static int32_t clz64(int64_t x) { return x ? __builtin_clzll((unsigned long long)x) : 64; }
"""
for _bits in (32, 64):
    for _name, _op in (("div", "/"), ("rem", "%")):
        _t = f"int{_bits}_t"
        _overflow = "a" if _name == "div" else "0"
        HEADER += f"""
static {_t} {_name}{_bits}({_t} a,{_t} b) {{
    if (!b) {{ fault = 1; return 0; }}
    if (a == INT{_bits}_MIN && b == -1) return {_overflow};
    return a {_op} b;
}}
"""
        HEADER += f"""
static {_t} program_{_name}{_bits}({_t} a,{_t} b) {{
    mark(b != 0); return {_name}{_bits}(a,b);
}}
"""


@dataclass(frozen=True)
class Value:
    kind: str
    code: str


def cast(kind, value):
    require(
        kind == value.kind
        or kind == "long"
        and value.kind == "int"
        or kind == "double"
        and value.kind == "int"
    )
    return Value(kind, f"(({C_TYPE[kind]})({value.code}))")


def member(node):
    if (
        isinstance(node, jt.MemberReference)
        and not node.qualifier
        and not node.selectors
        and not node.prefix_operators
        and not node.postfix_operators
    ):
        return node.member
    return None


def integer_literal(n):
    require(isinstance(n, jt.Literal) and re.fullmatch(r"(?:0|[1-9][0-9]*)[lL]?", n.value))
    kind = "long" if n.value[-1] in "Ll" else "int"
    digits = n.value.rstrip("lL")
    val = int(digits)
    require(val <= (1 << (63 if kind == "long" else 31)) - 1)
    return Value(kind, f"INT{64 if kind == 'long' else 32}_C({val})")


class Translator:
    def __init__(self, parameters):
        self.names = {n: Value("int", f"a{i}") for i, n in enumerate(parameters)}
        self.fresh = 0
        self.in_program = False

    def expression(self, n):
        require(
            n is not None
            and not getattr(n, "selectors", None)
            and not getattr(n, "postfix_operators", None)
        )
        if isinstance(n, jt.Literal):
            if n.value in ("true", "false"):
                v = Value("boolean", "1" if n.value == "true" else "0")
            else:
                v = integer_literal(n)
        elif isinstance(n, jt.MemberReference):
            if n.qualifier:
                kinds = {"Integer": "int", "Long": "long"}
                require(n.qualifier in kinds and n.member in ("MIN_VALUE", "MAX_VALUE"))
                kind = kinds[n.qualifier]
                v = Value(kind, "INT" + ("32" if kind == "int" else "64") + "_" + n.member[:3])
            else:
                require(n.member in self.names)
                v = self.names[n.member]
        elif isinstance(n, jt.TernaryExpression):
            require(not self.in_program)
            cond = self.expression(n.condition)
            a, b = self.expression(n.if_true), self.expression(n.if_false)
            require(cond.kind == "boolean" and a.kind == b.kind)
            v = Value(a.kind, f"(({cond.code}) ? ({a.code}) : ({b.code}))")
        elif isinstance(n, jt.Cast):
            require(not n.type.dimensions)
            v = cast(type_to_string(n.type), self.expression(n.expression))
        elif isinstance(n, jt.MethodInvocation):
            require(len(n.arguments) == 1 and not n.type_arguments)
            x = self.expression(n.arguments[0])
            if (n.qualifier, n.member) == ("Math", "abs"):
                require(x.kind == "int")
                v = Value("int", f"abs32({x.code})")
            elif (n.qualifier, n.member) == ("Long", "numberOfLeadingZeros"):
                require(x.kind in INTEGRAL)
                v = Value("int", f"clz64({x.code})")
            else:
                raise Outside()
        elif isinstance(n, jt.BinaryOperation):
            a, b = self.expression(n.operandl), self.expression(n.operandr)
            op = n.operator
            if a.kind == b.kind == "boolean":
                require(op in ("&&", "||", "==", "!=") and not (self.in_program and op in ("&&", "||")))
                v = Value("boolean", f"(({a.code}) {op} ({b.code}))")
            else:
                require(a.kind in INTEGRAL and b.kind in INTEGRAL)
                k = "long" if "long" in (a.kind, b.kind) else "int"
                if op in ("/", "%"):
                    fn = ("div" if op == "/" else "rem") + ("32" if k == "int" else "64")
                    if self.in_program:
                        fn = "program_" + fn
                    v = Value(k, f"{fn}({a.code},{b.code})")
                else:
                    require(
                        op
                        in (
                            "+",
                            "-",
                            "*",
                            "<",
                            "<=",
                            ">",
                            ">=",
                            "==",
                            "!=",
                            "&",
                            "|",
                            "^",
                        )
                    )
                    v = Value(
                        "boolean" if op in ("<", "<=", ">", ">=", "==", "!=") else k,
                        f"(({a.code}) {op} ({b.code}))",
                    )
        else:
            raise Outside()
        for op in reversed(getattr(n, "prefix_operators", None) or []):
            require(op in ("+", "-", "~") and v.kind in INTEGRAL or op == "!" and v.kind == "boolean")
            v = Value(v.kind, f"({op}({v.code}))")
        return v

    def block(self, items, returned):
        old = self.names.copy()
        code = "\n".join(self.statement(n, returned) for n in items or [])
        self.names = old
        return "{\n" + code + "\n}"

    def guarded_statement(self, n, returned):
        return self.block(n.statements if isinstance(n, jt.BlockStatement) else [n], returned)

    def statement(self, n, returned):
        require(not getattr(n, "label", None))
        if isinstance(n, jt.LocalVariableDeclaration):
            expr = n.declarators
        elif isinstance(n, (jt.WhileStatement, jt.IfStatement)):
            expr = n.condition
        else:
            expr = getattr(n, "expression", None)
        roots = expr if isinstance(expr, list) else [expr]
        require(
            sum(
                isinstance(v, jt.BinaryOperation) and v.operator in ("/", "%")
                for root in roots
                if root is not None
                for _, v in root
            )
            <= 1
        )
        if isinstance(n, jt.LocalVariableDeclaration):
            kind = type_to_string(n.type)
            require(kind in INTEGRAL and len(n.declarators) == 1)
            decl = n.declarators[0]
            require(not decl.dimensions and decl.name not in self.names)
            val = cast(kind, self.expression(decl.initializer))
            self.fresh += 1
            name = f"v{self.fresh}"
            self.names[decl.name] = Value(kind, name)
            return f"{C_TYPE[kind]} {name}={val.code}; if(fault) return 0;"
        if isinstance(n, jt.StatementExpression):
            a = n.expression
            require(
                isinstance(a, jt.Assignment) and a.type == "=" and member(a.expressionl) in self.names
            )
            var = self.names[member(a.expressionl)]
            val = cast(var.kind, self.expression(a.value))
            return f"{var.code}={val.code}; if(fault) return 0;"
        if isinstance(n, (jt.IfStatement, jt.WhileStatement)):
            cond = self.expression(n.condition)
            require(cond.kind == "boolean")
            self.fresh += 1
            test = f"c{self.fresh}"
            checked = f"_Bool {test}={cond.code}; if(fault) return 0;"
            if isinstance(n, jt.IfStatement):
                code = f"{{{checked} if(mark({test})) " + self.guarded_statement(
                    n.then_statement, returned
                )
                if n.else_statement:
                    code += " else " + self.guarded_statement(n.else_statement, returned)
                return code + "}"
            body = self.guarded_statement(n.body, returned)
            return f"for(;;){{ {checked} if(!mark({test})) break; if(++steps>1000 || ++fuel>50000000ULL){{fault=2;return 0;}} {body} }}"
        if isinstance(n, jt.BlockStatement):
            return self.block(n.statements, returned)
        if isinstance(n, jt.ReturnStatement):
            val = cast(returned, self.expression(n.expression))
            return f"return {val.code};"
        if isinstance(n, jt.ThrowStatement):
            expr = n.expression
            require(
                isinstance(expr, jt.ClassCreator)
                and type_to_string(expr.type) == "ArithmeticException"
                and not expr.arguments
                and not expr.body
                and not expr.selectors
                and not expr.qualifier
            )
            return "fault=1; return 0;"
        raise Outside()


def contract(output_type, source, name, defined, tx):
    require(
        isinstance(defined, jt.BinaryOperation)
        and defined.operator == "=="
        and not any(
            getattr(defined, k, None) for k in ("prefix_operators", "postfix_operators", "selectors")
        )
    )
    lhs, rhs = defined.operandl, defined.operandr
    double_compare = (
        source == "return"
        and output_type == "double"
        and isinstance(lhs, jt.MethodInvocation)
        and lhs.qualifier == "Double"
        and lhs.member == "compare"
        and len(lhs.arguments) == 2
        and all(
            not getattr(lhs, k, None)
            for k in (
                "prefix_operators",
                "postfix_operators",
                "selectors",
                "type_arguments",
            )
        )
        and isinstance(rhs, jt.Literal)
        and rhs.value == "0"
        and all(
            not getattr(rhs, k, None) for k in ("prefix_operators", "postfix_operators", "selectors")
        )
    )
    if output_type == "double":
        require(double_compare)
        lhs, rhs = lhs.arguments
    if member(rhs) == name:
        lhs, rhs = rhs, lhs
    require(member(lhs) == name)
    value = tx.expression(rhs)
    if source == "exception":
        require(
            output_type == "int"
            and value.kind == "int"
            and isinstance(rhs, jt.Literal)
            and not rhs.prefix_operators
            and rhs.value in ("0", str(EXCEPTION_CODES["java.lang.ArithmeticException"]))
        )
    else:
        value = cast(output_type, value)
    return value


def translate(verifier, scenario):
    p, s = verifier.program, verifier.spec
    params = list(s.inputs)
    require(
        p.method_name == s.method
        and 1 < len(params) <= 3
        and list(p.parameters) == params
        and all(s.inputs[n].type == p.parameters[n] == "int" for n in params)
    )
    require(
        not p.tree.package
        and not p.tree.imports
        and len(p.tree.types) == 1
        and not p.class_decl.extends
        and not p.class_decl.implements
        and all(isinstance(n, jt.MethodDeclaration) for n in p.class_decl.body)
        and "static" in p.method.modifiers
        and not p.method.modifiers & {"synchronized", "abstract", "native"}
        and not p.method.throws
        and not any(x.varargs for x in p.method.parameters)
    )
    hidden = {"Math", "Long", "Integer", "Double", "ArithmeticException"}
    require(
        p.class_name not in hidden
        and not set(params) & hidden
        and not any(n.name in hidden for _, n in p.method.filter(jt.VariableDeclarator))
    )
    returned = p.return_type
    require(returned in ("int", "double"))
    bounds = [effective_bounds(s.inputs[n], s.config) for n in params]
    require(
        all(type(lo) is int and type(hi) is int and -(2**31) <= lo <= hi < 2**31 for lo, hi in bounds)
    )
    size = prod(hi - lo + 1 for lo, hi in bounds)
    require(0 < size <= 1_100_000)
    testing = parse_expression(scenario.testing_condition)
    require(
        any(
            n.qualifier == "Long" and n.member == "numberOfLeadingZeros"
            for _, n in testing.filter(jt.MethodInvocation)
        )
    )
    tx = Translator(params)
    guard = tx.expression(testing)
    require(guard.kind == "boolean")
    d = parse_expression(scenario.defining_condition)
    outs = {
        n.member for _, n in d.filter(jt.MemberReference) if not n.qualifier and n.member in s.outputs
    }
    require(len(outs) == 1)
    name = outs.pop()
    var = s.outputs[name]
    source = var.source or ("return" if name == "return_value" else name)
    require(source == "return" and var.type == returned or source == "exception" and var.type == "int")
    require(var.minimum is None and var.maximum is None)
    expected = contract(var.type, source, name, d, tx)
    args = ", ".join(tx.names[n].code for n in params)
    signature = ", ".join("int32_t " + tx.names[n].code for n in params)
    tx.in_program = True
    body = tx.block(p.method.body, returned)
    opens = []
    for i, (lo, hi) in enumerate(bounds):
        opens.append(f"for(int64_t k{i}={lo}LL;k{i}<={hi}LL;k{i}++){{int32_t a{i}=(int32_t)k{i};")
    witness = " ".join(f"first[slot][{i}]=a{i};" for i in range(len(params)))
    matched = "actual==want" if source == "return" else "fault==want"
    if source == "return":
        matched = "!fault && " + matched
    code = (
        HEADER
        + f"""
static {C_TYPE[returned]} method({signature}) {{int steps=0; {body} fault=2;return 0;}}
int main(void){{int32_t observed[256], raised[256];uint64_t keys[256]={{0}}; int32_t first[256][{len(params)}];int64_t count=0;
{"".join(opens)}
fault=0; _Bool ok={guard.code}; if(fault) return 3; if(!ok)continue;
{C_TYPE[expected.kind]} want={expected.code}; if(fault)return 3;
trace=1;
{C_TYPE[returned]} actual=method({args}); if(fault==2 || exceeded || !({matched}))return 4;
unsigned int slot=(trace ^ (trace>>19) ^ (trace>>37)) & 255;
unsigned int steps=0;
while(keys[slot] && keys[slot]!=trace){{if(++steps==256)return 5;slot=(slot+1)&255;}}
if(!keys[slot]){{keys[slot]=trace;observed[slot]=(int32_t)actual;raised[slot]=fault;{witness}}}
count++;
{"}" * len(params)}
printf("%lld\\n",(long long)count);
for(int k=0;k<256;k++)if(keys[k]){{printf("%d %d",raised[k],observed[k]);for(int i=0;i<{len(params)};i++)printf(" %d",first[k][i]);puts("");}}
return 0;
}}
"""
    )
    return code, name, size


def verify_bounded_kernel(verifier, scenario, started):
    if "numberOfLeadingZeros" not in scenario.testing_condition:
        return None
    try:
        code, name, size = translate(verifier, scenario)
        cc = shutil.which("cc")
        require(cc is not None)
        with tempfile.TemporaryDirectory(prefix="fsf-grid-") as tmp:
            directory = Path(tmp)
            cfile, exe = directory / "kernel.c", directory / "kernel"
            cfile.write_text(code, encoding="ascii")
            build = subprocess.run(
                [cc, "-std=c11", "-O2", "-fwrapv", cfile.name, "-o", exe.name],
                cwd=directory,
                capture_output=True,
                timeout=3,
            )
            require(build.returncode == 0)
            run_started = perf_counter_ns()
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=3)
            require(run.returncode == 0)
        lines = run.stdout.splitlines()
        require(1 < len(lines) <= 257)
        count = int(lines[0])
        require(0 < count <= size)
        derive = perf_counter_ns()
        paths = []
        for i, line in enumerate(lines[1:], 1):
            fault, observed, *coords = map(int, line.split())
            require(len(coords) == len(verifier.spec.inputs))
            witness = dict(zip(verifier.spec.inputs, coords))
            execution = verifier.executor.execute(witness)
            require(
                not execution.truncated
                and name in execution.outputs
                and fault in (0, 1)
                and execution.exception == ("java.lang.ArithmeticException" if fault else None)
                and (fault or execution.concrete_outputs.get("return_value") == observed)
            )
            condition = z3.simplify(execution.path_condition)
            paths.append(
                PathRecord(
                    i,
                    witness,
                    condition,
                    z3_text(condition),
                    dict(execution.outputs),
                    {n: z3_text(val) for n, val in execution.outputs.items()},
                    list(execution.trace),
                    execution.loop_iterations,
                    False,
                    execution.exception,
                )
            )
    except (
        Outside,
        FSFToolError,
        ArithmeticError,
        OSError,
        ValueError,
        subprocess.SubprocessError,
        z3.Z3Exception,
    ):
        return None
    finished = perf_counter_ns()
    msg = f"Checked all {count} admitted inputs in the {size}-element Java int input grid."
    return ScenarioResult(
        scenario.id,
        Judgment("sound", msg),
        Judgment(
            "complete",
            "Every admitted input produces the unique specified observation.",
        ),
        "complete",
        paths,
        [
            msg
            + " One concolic replay is stored for each distinct native branch and arithmetic-fault trace."
        ],
        (finished - started) / 1e6,
        0,
        {
            "dynamic_execution": (derive - run_started) / 1e6,
            "path_derivation": (run_started - started + finished - derive) / 1e6,
            "smt_solving": 0.0,
        },
    )

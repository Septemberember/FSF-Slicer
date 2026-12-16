import math
import re
from types import SimpleNamespace as NS

import javalang.tree as jt
from javalang.ast import Node
from javalang.tokenizer import tokenize

from fsf_tool.dataset import read_text_scenarios
from fsf_tool.executor import EXCEPTION_CODES
from fsf_tool.expression import effective_bounds, parse_expression
from fsf_tool.models import TYPE_LIMITS, FunctionalScenario

INTEGRAL = {"byte", "char", "short", "int", "long"}
BOX = {
    "int": "Integer",
    "boolean": "Boolean",
    "char": "Character",
    "byte": "Byte",
    "short": "Short",
    "long": "Long",
    "double": "Double",
    "String": "String",
}
PURE = {
    "Math": {"abs", "min", "max", "sqrt", "pow", "floor", "ceil", "floorDiv", "floorMod"},
    "Double": {"compare", "longBitsToDouble", "doubleToLongBits", "isNaN", "isInfinite", "isFinite"},
    "Integer": {
        "toString",
        "bitCount",
        "numberOfLeadingZeros",
        "numberOfTrailingZeros",
        "highestOneBit",
        "lowestOneBit",
        "rotateLeft",
        "rotateRight",
        "compare",
    },
    "Long": {
        "toString",
        "bitCount",
        "numberOfLeadingZeros",
        "numberOfTrailingZeros",
        "highestOneBit",
        "lowestOneBit",
        "rotateLeft",
        "rotateRight",
        "compare",
    },
    "java.math.BigInteger": {"valueOf"},
    "BigInteger": {"valueOf"},
    "String": {"valueOf"},
}
LOCAL_CALLS = {
    "add",
    "get",
    "set",
    "size",
    "intValue",
    "longValue",
    "modPow",
    "gcd",
    "shiftLeft",
    "multiply",
    "pow",
    "toLowerCase",
    "equals",
    "length",
    "charAt",
    "isEmpty",
    "trim",
    "substring",
}
KNOWN_TYPES = set(BOX) | set(BOX.values()) | {"ArrayList", "List", "BigInteger", "String", "Object"}
CONSTANTS = {
    "MAX_VALUE",
    "MIN_VALUE",
    "NaN",
    "POSITIVE_INFINITY",
    "NEGATIVE_INFINITY",
    "ONE",
    "ZERO",
    "TWO",
    "TEN",
    "PI",
    "E",
}
CLASSES = set(PURE) | {
    "Character",
    "Byte",
    "Short",
    "Boolean",
    "java.math.BigInteger.ONE",
    "BigInteger.ONE",
}
EXCEPTIONS = {
    "ArithmeticException",
    "IllegalArgumentException",
    "IllegalStateException",
    "RuntimeException",
    "NullPointerException",
    "IndexOutOfBoundsException",
    "ArrayIndexOutOfBoundsException",
    "NegativeArraySizeException",
    "StringIndexOutOfBoundsException",
    "NumberFormatException",
}


JVM_EXCEPTION_CODES = dict(EXCEPTION_CODES)
for simple_name in sorted(EXCEPTIONS):
    label = "java.lang." + simple_name
    if label not in JVM_EXCEPTION_CODES:
        JVM_EXCEPTION_CODES[label] = max([1000, *JVM_EXCEPTION_CODES.values()]) + 1


class Unsupported(ValueError):
    pass


def walk(node, path=()):
    if isinstance(node, list):
        for n in node:
            yield from walk(n, path + (node,))
    elif isinstance(node, Node):
        yield path, node
        for attr in dict.fromkeys([*node.attrs, "selectors"]):
            yield from walk(getattr(node, attr, None), path + (node,))


def members(node):
    return {n.member for _, n in walk(node) if isinstance(n, jt.MemberReference) and not n.qualifier}


def tighten(lo, hi, op, v):
    if op in ("==", ">", ">="):
        lo = max(lo, v + (op == ">"))
    if op in ("==", "<", "<="):
        hi = min(hi, v - (op == "<"))
    return lo, hi


def tokens(expression):
    return tuple(t.value for t in tokenize(expression + " "))


def strip_outer(t):
    while t and t[0] == "(":
        depth = 0
        for idx, w in enumerate(t):
            depth += (w == "(") - (w == ")")
            if depth == 0:
                break
        if idx != len(t) - 1:
            break
        t = t[1:-1]
    return t


def divide(t, operator):
    parts = []
    start = 0
    depth = 0
    for idx, w in enumerate(t):
        if w in ("(", "[", "{"):
            depth += 1
        elif w in (")", "]", "}"):
            depth -= 1
        elif depth == 0:
            if w == "?" and operator != ",":
                return [t]
            if w == operator:
                parts.append(t[start:idx])
                start = idx + 1
    return parts + [t[start:]]


def flatten(t, operator):
    t = strip_outer(t)
    if operator == "&&" and len(divide(t, "||")) > 1:
        return [t]
    parts = divide(t, operator)
    if len(parts) == 1:
        return [t]
    return [leaf for part in parts for leaf in flatten(part, operator)]


def literal_comparison(t):
    z = " ".join(strip_outer(t))
    m = re.fullmatch(r"([A-Za-z_$][\w$]*) (==|>=|>|<=|<) ([+-] )?(0|[1-9][0-9]*)[lL]?", z)
    if m:
        return m[1], m[2], int((m[3] or "").strip() + m[4])
    m = re.fullmatch(r"([+-] )?(0|[1-9][0-9]*)[lL]? (==|>=|>|<=|<) ([A-Za-z_$][\w$]*)", z)
    if m:
        return (
            m[4],
            {"==": "==", ">": "<", "<": ">", ">=": "<=", "<=": ">="}[m[3]],
            int((m[1] or "").strip() + m[2]),
        )
    return None


def input_ranges(spec, testing):
    ranges = {}
    initial = 1
    bounds = []
    for term in flatten(tokens(testing), "&&"):
        bound = literal_comparison(term)
        if bound:
            bounds.append(bound)
        if any(x in term for x in ("/", "%", "(", ".", "[")):
            break
    for key, var in spec.inputs.items():
        if var.type == "boolean":
            lo, hi = 0, 1
        elif var.type in INTEGRAL:
            lo, hi = effective_bounds(var, spec.config)
            tlo, thi = TYPE_LIMITS[var.type]
            lo = max(lo, tlo)
            hi = min(hi, thi)
        else:
            raise Unsupported("Discrete input grid unavailable for " + var.type)
        initial *= max(0, hi - lo + 1)
        for name, op, n in bounds:
            if name == key and var.type in INTEGRAL:
                lo, hi = tighten(lo, hi, op, n)
        ranges[key] = (lo, hi)
    return initial, ranges


def selector(path):
    return (
        len(path) >= 2
        and isinstance(path[-1], list)
        and getattr(path[-2], "selectors", None) is path[-1]
    )


def safe_call(node, names, program):
    if node.qualifier in PURE and node.member in PURE[node.qualifier]:
        return True
    if node.qualifier in ("BigInteger.ONE", "java.math.BigInteger.ONE") and node.member == "shiftLeft":
        return True
    if program and node.qualifier == "System.out" and node.member in ("print", "println"):
        return True
    return node.member in (
        LOCAL_CALLS
        if program
        else {
            "equals",
            "intValue",
            "longValue",
            "modPow",
            "gcd",
            "shiftLeft",
            "multiply",
            "pow",
            "length",
            "isEmpty",
        }
    ) and (not node.qualifier or node.qualifier in names)


def safe_spec(text, names):
    if "\\u" in text:
        raise Unsupported("Unicode escapes in specification source are unsupported.")
    tree = parse_expression(text)
    for path, n in walk(tree):
        if isinstance(n, jt.MethodInvocation):
            if not safe_call(n, names, False):
                raise Unsupported("Unsupported specification call " + str(n.qualifier) + "." + n.member)
            if not n.qualifier and not selector(path):
                raise Unsupported("Unqualified specification call.")
        elif isinstance(n, jt.MemberReference):
            if not (
                (not n.qualifier and n.member in names)
                or (n.qualifier in CLASSES and n.member in CONSTANTS)
            ):
                raise Unsupported(
                    "Unrecognized specification member " + str(n.qualifier) + "." + n.member
                )
        elif isinstance(n, jt.BasicType):
            if n.name not in BOX or n.dimensions:
                raise Unsupported("Non-scalar specification cast.")
        elif not isinstance(n, (jt.BinaryOperation, jt.TernaryExpression, jt.Cast, jt.Literal)):
            raise Unsupported("Unsupported specification node: " + type(n).__name__)
        if set(getattr(n, "prefix_operators", []) or []) & {"++", "--"} or getattr(
            n, "postfix_operators", None
        ):
            raise Unsupported("Side effects in specification.")
    return tree


def safe_program(p):
    cls = p.class_decl
    if (
        not isinstance(cls, jt.ClassDeclaration)
        or p.tree.package
        or len(p.tree.types) != 1
        or cls.name in CLASSES | KNOWN_TYPES | EXCEPTIONS | {"System", "ScenarioSpec", "RunJava"}
        or cls.extends
        or cls.implements
        or any(not isinstance(n, jt.MethodDeclaration) for n in cls.body)
    ):
        raise Unsupported("Class state, custom types, inheritance, or name shadowing.")
    if not "static" in p.method.modifiers or p.method.modifiers & {"synchronized", "native", "abstract"}:
        raise Unsupported("Requires an ordinary static target.")
    if any(
        x.static
        or (
            (x.wildcard, x.path)
            not in {
                (True, "java.util"),
                (False, "java.math.BigInteger"),
                (False, "java.util.ArrayList"),
                (False, "java.util.List"),
            }
        )
        for x in p.tree.imports
    ):
        raise Unsupported("Unverified Java imports.")
    if p.return_type not in BOX or set(p.parameters.values()) - INTEGRAL - {"boolean"}:
        raise Unsupported("Interface requires scalar integral/Boolean inputs and a supported return.")
    heap_names = set()
    for _, declaration in p.method.filter(jt.LocalVariableDeclaration):
        for var in declaration.declarators:
            if (
                declaration.type.dimensions
                or var.dimensions
                or declaration.type.name in {"ArrayList", "List", "Object"}
            ):
                heap_names.add(var.name)
    for path, var in p.method.filter(jt.MemberReference):
        if var.member not in heap_names or var.qualifier or getattr(var, "selectors", []):
            continue
        if not path or not isinstance(path[-1], jt.EnhancedForControl):
            raise Unsupported("An unindexed heap reference escapes its local use.")
    locals_ = {n.name for _, n in p.method.filter(jt.VariableDeclarator)} | set(p.parameters)
    permitted = {
        "MethodDeclaration",
        "FormalParameter",
        "BasicType",
        "ReferenceType",
        "TypeArgument",
        "LocalVariableDeclaration",
        "VariableDeclaration",
        "VariableDeclarator",
        "ArrayCreator",
        "ArrayInitializer",
        "ArraySelector",
        "ClassCreator",
        "BlockStatement",
        "ReturnStatement",
        "ThrowStatement",
        "StatementExpression",
        "ForStatement",
        "ForControl",
        "EnhancedForControl",
        "WhileStatement",
        "DoStatement",
        "IfStatement",
        "BreakStatement",
        "ContinueStatement",
        "SwitchStatement",
        "SwitchStatementCase",
        "Assignment",
        "TernaryExpression",
        "Cast",
        "BinaryOperation",
        "MemberReference",
        "MethodInvocation",
        "Literal",
    }
    for path, n in walk(p.method):
        if type(n).__name__ not in permitted:
            raise Unsupported("Unsupported program node: " + type(n).__name__)
        if (
            isinstance(n, jt.ArrayCreator)
            or isinstance(n, jt.ClassCreator)
            and n.type.name == "ArrayList"
        ):
            local = isinstance(path[-1], jt.VariableDeclarator) and path[-1].initializer is n
            string_chars = (
                isinstance(n, jt.ArrayCreator)
                and n.type.name == "char"
                and len(path) >= 2
                and isinstance(path[-2], jt.ClassCreator)
                and path[-2].type.name == "String"
                and path[-2].arguments is path[-1]
            )
            if not (local or string_chars):
                raise Unsupported("Fresh heap value escapes through an expression.")
        if isinstance(n, jt.MethodInvocation):
            if not safe_call(n, locals_, True) or (not n.qualifier and not selector(path)):
                raise Unsupported(
                    "External or unqualified program call " + str(n.qualifier) + "." + n.member
                )
        elif isinstance(n, jt.ReferenceType):
            if n.name not in KNOWN_TYPES | EXCEPTIONS:
                raise Unsupported("Unsupported reference type " + n.name)
        elif isinstance(n, jt.ClassCreator):
            if n.type.name not in {"String", "ArrayList"} | EXCEPTIONS or n.body:
                raise Unsupported("Unsupported construction.")
        elif isinstance(n, jt.MemberReference):
            if n.qualifier and not (
                n.qualifier in CLASSES
                and n.member in CONSTANTS
                or n.qualifier in locals_
                and n.member == "length"
            ):
                raise Unsupported("External field access.")
    return True


def output_interval(clauses, name, kind, ranges, spec_var):
    lo, hi = TYPE_LIMITS[kind]
    if spec_var.minimum is not None:
        lo = max(lo, spec_var.minimum)
    if spec_var.maximum is not None:
        hi = min(hi, spec_var.maximum)
    for clause in clauses:
        bound = literal_comparison(clause)
        if bound and bound[0] == name:
            lo, hi = tighten(lo, hi, *bound[1:])
        shape = ("(", "long", ")", name, "*", name)
        if kind == "int" and clause[: len(shape)] == shape and len(clause) == len(shape) + 2:
            op, upper = clause[-2:]
            if op not in ("<", "<="):
                continue
            if upper in ranges:
                upper = ranges[upper][1]
            elif re.fullmatch(r"0|[1-9][0-9]*", upper):
                upper = int(upper)
            else:
                continue
            upper -= int(op == "<")
            if upper < 0:
                return 1, 0
            extent = math.isqrt(upper)
            lo, hi = max(lo, -extent), min(hi, extent)
    return lo, hi


def call_args(words, qualifier, method):
    if words[:4] != (qualifier, ".", method, "(") or words[-1:] != (")",):
        return []
    inner = strip_outer(words[3:])
    if inner == words[3:]:
        return []
    return [strip_outer(a) for a in divide(inner, ",")]


def fixed(term, name, kind):
    if kind == "double" and call_args(term, "Double", "isNaN") == [(name,)]:
        return ("Double", ".", "NaN"), False
    sides = divide(term, "==")
    if len(sides) != 2:
        return None
    sides = [strip_outer(p) for p in sides]
    for a, b in (sides, sides[::-1]):
        if a == (name,) and name not in b:
            return b, kind == "double"
        if kind == "double":
            args = call_args(a, "Double", "compare")
            if len(args) == 2 and b == ("0",):
                for y, e in (args, args[::-1]):
                    if y == (name,) and name not in e:
                        return e, False
            left = call_args(a, "Double", "doubleToLongBits")
            right = call_args(b, "Double", "doubleToLongBits")
            if left == [(name,)] and len(right) == 1 and name not in right[0]:
                return right[0], False
    return None


def candidate_lines(text, name, var, ranges, limit, marker):
    vs = marker + "values"
    v = marker + "value"
    i = marker + "i"
    if var.type == "boolean":
        return [f"{vs}.add(false); {vs}.add(true);"], "Boolean codomain"
    stream = list(tokenize(text + " "))
    words = tuple(t.value for t in stream)
    lines = text.splitlines(keepends=True)
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line))

    def materialize(expr):
        if expr == ("Double", ".", "NaN"):
            return "Double.NaN"
        for j in range(len(words) - len(expr) + 1):
            if words[j : j + len(expr)] == expr:
                first, last = stream[j], stream[j + len(expr) - 1]
                a = starts[first.position.line - 1] + first.position.column - 1
                b = starts[last.position.line - 1] + last.position.column - 1 + len(last.value)
                return text[a:b]
        raise Unsupported("Failed to recover exact specification substring.")

    def string_cover(t):
        if t in ((name, "==", "null"), ("null", "==", name)):
            return [f"{vs}.add(null);"], "Null String"
        if t[-5:] != (".", "equals", "(", name, ")") or name in t[:-5] or not t[:-5]:
            raise Unsupported("String output is not fixed by content equality.")
        recv = t[:-5]
        if recv != strip_outer(recv) or len(recv) == 1 or call_args(recv, "String", "valueOf"):
            return [f"{{ String {v}=({materialize(recv)}); {vs}.add({v}); }}"], "String content equality"
        raise Unsupported("Unbounded String receiver.")

    def total_residual(clause):
        tree = parse_expression(materialize(clause))
        for _, op in walk(tree):
            if isinstance(op, jt.BinaryOperation) and op.operator in ("/", "%"):
                if not (
                    isinstance(op.operandr, jt.Literal)
                    and re.fullmatch(r"[1-9][0-9]*[lL]?", op.operandr.value)
                ):
                    raise Unsupported("Partial division in a non-enumerated condition.")
            if isinstance(op, jt.MethodInvocation) and (
                op.qualifier not in ("Integer", "Long", "Double", "Math")
                or op.member in ("floorMod", "floorDiv")
            ):
                raise Unsupported("Partial method call in a non-enumerated condition.")

    def cover_term(term):
        term = strip_outer(term)
        depth = nest = 0
        question = None
        for pos, symbol in enumerate(term):
            if symbol in ("(", "[", "{"):
                depth += 1
            elif symbol in (")", "]", "}"):
                depth -= 1
            elif not depth:
                if symbol == "?":
                    if not nest:
                        question = pos
                    nest += 1
                if symbol == ":" and nest:
                    nest -= 1
                    if nest == 0:
                        guard = term[:question]
                        if name in guard:
                            raise Unsupported("Output-dependent ternary guard lacks a finite cover.")
                        yes, yp = cover_term(term[question + 1 : pos])
                        no, np = cover_term(term[pos + 1 :])
                        return [
                            "if ("
                            + materialize(guard)
                            + ") { "
                            + " ".join(yes)
                            + " } else { "
                            + " ".join(no)
                            + " }"
                        ], "Conditional (" + yp + ", " + np + ")"
        terms = flatten(term, "||")
        if len(terms) > 1:
            all_lines = []
            proofs = []
            for t in terms:
                part, proof = cover_term(t)
                all_lines.extend(part)
                proofs.append(proof)
            return all_lines, "Union of (" + ", ".join(proofs) + ")"
        if var.type == "String":
            return string_cover(terms[0])
        clauses = flatten(terms[0], "&&")
        for c in clauses:
            item = fixed(c, name, var.type)
            if item:
                for other in clauses:
                    if other != c:
                        total_residual(other)
                expr, zeros = item
                body = f"{var.type} {v}=({materialize(expr)}); {vs}.add({v});"
                if zeros:
                    body += f" if ({v}==0.0d) {vs}.add(-{v});"
                return ["{ " + body + " }"], "Typed output equality"
        if var.type in INTEGRAL:
            for clause in clauses:
                total_residual(clause)
            lo, hi = output_interval(clauses, name, var.type, ranges, var)
            if hi < lo:
                return [], "Empty integral output interval"
            if hi - lo + 1 <= limit:
                return [
                    f"for(long {i}={lo}L;;{i}++){{{vs}.add(({var.type}){i});if({i}=={hi}L)break;}}"
                ], f"Certified output interval [{lo},{hi}]"
        raise Unsupported("No proven finite covering set of specified outputs.")

    return cover_term(words)


def build_spec(spec, scenario, limit=4096):
    names = set(spec.inputs)
    safe_spec(scenario.testing_condition, names)
    d = safe_spec(scenario.defining_condition, names | set(spec.outputs))
    refs = {w for w in tokens(scenario.defining_condition) if w in spec.outputs}
    if len(refs) != 1:
        raise Unsupported("Requires one selected output.")
    name = refs.pop()
    var = spec.outputs[name]
    source = var.source or ("return" if name == "return_value" else name)
    full, ranges = input_ranges(spec, scenario.testing_condition)
    if var.type not in BOX:
        raise Unsupported("Unsupported output type.")
    for _, node in walk(d):
        if (
            isinstance(node, jt.BinaryOperation)
            and node.operator in ("/", "%")
            and name in members(node.operandr)
            or isinstance(node, jt.MethodInvocation)
            and node.qualifier == name
        ):
            raise Unsupported("Potentially partial D operation on an unrestricted output.")
    marker = "__fsf_"
    while any(n.startswith(marker) for n in names | {name}):
        marker += "_"
    candidates, proof = candidate_lines(scenario.defining_condition, name, var, ranges, limit, marker)
    vs = marker + "values"
    arr = marker + "args"
    observed = marker + "observed"
    decl = " ".join(
        f"{v.type} {n}=({BOX[v.type]}){arr}[{i}];" for i, (n, v) in enumerate(spec.inputs.items())
    )
    guard = scenario.defining_condition

    def bound_literal(v):
        if var.type == "double":
            return float(v).hex()
        return str(v) + ("L" if var.type == "long" else "")

    if var.minimum is not None:
        guard = f"({guard}) && ({name} >= {bound_literal(var.minimum)})"
    if var.maximum is not None:
        guard = f"({guard}) && ({name} <= {bound_literal(var.maximum)})"
    if source == "return":
        project = "return exception==null? value : RunJava.NO_RETURN;"
    elif source == "exception" and var.type == "boolean":
        project = "return exception!=null;"
    elif source == "exception" and var.type == "int":
        project = (
            "if(exception==null)return 0; switch(exception){"
            + " ".join(f'case "{k}":return {v};' for k, v in JVM_EXCEPTION_CODES.items())
            + 'default: throw new IllegalArgumentException("Unmodeled exception projection: "+exception);}'
        )
    else:
        raise Unsupported("Unmodeled output projection.")
    code = f"""import java.util.*;
import java.math.BigInteger;
public class ScenarioSpec implements RunJava.Spec {{
 public boolean applies(Object[] {arr}) {{ {decl} return ({scenario.testing_condition}); }}
 public boolean allows(Object[] {arr},Object {observed}) {{ {decl} {var.type} {name}=({BOX[var.type]}){observed}; return ({guard}); }}
 public Object[] candidates(Object[] {arr}) {{ {decl} LinkedHashSet<Object> {vs}=new LinkedHashSet<>(); {" ".join(candidates)} if ({vs}.size()>{limit}) throw new IllegalStateException("Output candidate budget exceeded"); return {vs}.toArray(); }}
 public Object project(Object value,String exception) {{ {project} }}
}}
"""
    return code, full, ranges, proof


def scalar(name, kind, source=None):
    return NS(name=name, type=kind, minimum=None, maximum=None, source=source)


def raw_inputs(java, bound):
    inputs = {name: scalar(name, kind) for name, kind in java.parameters.items()}
    for v in inputs.values():
        if v.type in TYPE_LIMITS and v.type != "char":
            lo, hi = TYPE_LIMITS[v.type]
            v.minimum, v.maximum = max(-bound, lo), min(bound, hi)
    return inputs


def raw_spec(java, raw, sid, bound):
    row = next(s for s in read_text_scenarios(raw) if f"T{s.index}" == sid)
    if row.defining == "Diverges":
        raise Unsupported("Divergence is outside the finite observation codomain.")
    inputs = raw_inputs(java, bound)
    if row.defining != "Exception":
        name = "return_value"
        v = scalar(name, java.return_type, "return")
        d = row.defining
    else:
        name = "raised" if row.note is None else "exception"
        while name in inputs:
            name = "_" + name
        if row.note is None:
            d, v = name, scalar(name, "boolean", "exception")
        else:
            cls = row.note if "." in row.note else "java.lang." + row.note
            if cls not in JVM_EXCEPTION_CODES:
                raise Unsupported(
                    "Named exception is absent from the tool's exception-code projection: " + cls
                )
            d, v = f"{name} == {JVM_EXCEPTION_CODES[cls]}", scalar(name, "int", "exception")
    if name in inputs:
        raise Unsupported("Name collision in the raw specification.")
    scenario = FunctionalScenario(sid, row.testing, d)
    return NS(
        method=java.method_name,
        inputs=inputs,
        outputs={name: v},
        config=NS(default_int_min=-bound, default_int_max=bound),
    ), scenario

from __future__ import annotations

import ast
import math
import struct
import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Mapping, Callable

import javalang
import z3

from .errors import ExpressionError, UnsupportedJavaError
from .models import TYPE_LIMITS
from .java_parser import JavaParser, walk_nodes

INTEGER_TYPES = set(TYPE_LIMITS)
REAL_TYPES = {"float", "double"}
BOOLEAN_TYPES = {"bool", "boolean"}
CONSTANT_CLASSES = {"Integer", "Long", "Short", "Byte", "Character", "Double"}
INT_BIT_METHODS = {"bitCount", "highestOneBit"}


def normalize_type(type_name):
    kind = type_name.replace("java.lang.", "").strip()
    return "boolean" if kind == "bool" else kind


def make_symbol(name, type_name):
    kind = normalize_type(type_name)
    if kind == "boolean":
        return z3.Bool(name)
    if kind in INTEGER_TYPES:
        return z3.BitVec(name, 64 if kind == "long" else 32)
    if kind == "double":
        return z3.FP(name, z3.Float64())
    if kind == "float":
        raise UnsupportedJavaError("Java binary32 floating-point verification is not supported.")
    raise ExpressionError(f"Unsupported variable type: {type_name}")


def effective_bounds(spec, config):
    kind = normalize_type(spec.type)
    if kind == "boolean":
        return None, None
    defaults = (
        TYPE_LIMITS[kind]
        if kind in {"byte", "short", "char"}
        else (config.default_int_min, config.default_int_max)
    )
    return (
        defaults[0] if spec.minimum is None else spec.minimum,
        defaults[1] if spec.maximum is None else spec.maximum,
    )


def domain_constraint(symbols, specs, config):
    terms = []
    for name, symbol in symbols.items():
        low, high = effective_bounds(specs[name], config)
        if low is not None:
            terms.extend([symbol >= low, symbol <= high])
    return z3.And(*terms)


def output_constraint(symbols, specs):
    terms = []
    for name, symbol in symbols.items():
        spec = specs[name]
        limits = TYPE_LIMITS.get(normalize_type(spec.type))
        if normalize_type(spec.type) == "double":
            if spec.minimum is not None:
                terms.append(symbol >= spec.minimum)
            if spec.maximum is not None:
                terms.append(symbol <= spec.maximum)
        elif limits:
            lo = limits[0] if spec.minimum is None else spec.minimum
            hi = limits[1] if spec.maximum is None else spec.maximum
            terms.extend([symbol >= lo, symbol <= hi])
    return z3.And(*terms)


@lru_cache(maxsize=1024)
def parse_expression(text):
    parts = re.split(r"""('(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*")""", text)
    for i in range(0, len(parts), 2):
        for a, b in {
            "\u2227": "&&",
            "\u2228": "||",
            "\xac": "!",
            "\u2264": "<=",
            "\u2265": ">=",
            "\u2260": "!=",
        }.items():
            parts[i] = parts[i].replace(a, b)
    normalized = "".join(parts)
    try:
        parser = JavaParser(javalang.tokenizer.tokenize(normalized + " ;"))
        node = parser.parse_expression()
        parser.accept(";")
        if not isinstance(parser.tokens.look(), javalang.tokenizer.EndOfInput):
            raise ValueError("trailing tokens")
        return node
    except Exception as exc:
        raise ExpressionError(f"Invalid Java-style expression '{text}': {exc}") from exc


def collect_uses(node):
    if node is None:
        return set()
    return {
        n.member if not n.qualifier else n.qualifier.split(".")[0]
        for n in walk_nodes(node)
        if isinstance(n, javalang.tree.MemberReference) and n.qualifier not in CONSTANT_CLASSES
    }


def expression_variables(text_or_node):
    return collect_uses(
        parse_expression(text_or_node) if isinstance(text_or_node, str) else text_or_node
    )


def _literal(value):
    raw = value.replace("_", "")
    if raw in {"true", "false"}:
        return raw == "true"
    if raw.startswith("'"):
        try:
            val = ast.literal_eval(raw)
            if len(val) != 1 or ord(val) > 65535:
                raise ValueError()
            return ord(val)
        except Exception as exc:
            raise ExpressionError(f"Invalid Java character: {value}") from exc
    if raw.startswith('"') or raw == "null":
        raise UnsupportedJavaError("String and reference values are not scalar integers.")
    kind = _literal_type(raw)
    if kind == "float":
        raise UnsupportedJavaError("Java binary32 literals are not supported.")
    if kind == "double":
        number = raw.rstrip("dD")
        return float.fromhex(number) if number.lower().startswith("0x") else float(number)
    raw = raw.rstrip("lL")
    try:
        return int(
            raw,
            16
            if raw.lower().startswith("0x")
            else 2
            if raw.lower().startswith("0b")
            else 8
            if len(raw) > 1 and raw.startswith("0")
            else 10,
        )
    except ValueError as exc:
        raise ExpressionError(f"Invalid integer literal: {value}") from exc


def _literal_type(raw):
    raw = raw.replace("_", "")
    if raw in {"true", "false"}:
        return "boolean"
    if raw.startswith("'"):
        return "char"
    if raw.startswith('"') or raw == "null":
        return "reference"
    if raw[-1:] in {"l", "L"}:
        return "long"
    if raw.lower().startswith(("0x", "0b")) and "." not in raw and "p" not in raw.lower():
        return "int"
    if raw[-1:] in {"f", "F"}:
        return "float"
    if "." in raw or "e" in raw.lower() or "p" in raw.lower() or raw[-1:] in {"d", "D", "f", "F"}:
        return "double"
    return "int"


def _constant(qualifier, member):
    kinds = {
        "Integer": "int",
        "Long": "long",
        "Short": "short",
        "Byte": "byte",
        "Character": "char",
    }
    if qualifier == "Double" and member in {"NaN", "POSITIVE_INFINITY", "NEGATIVE_INFINITY"}:
        return {"NaN": math.nan, "POSITIVE_INFINITY": math.inf, "NEGATIVE_INFINITY": -math.inf}[
            member
        ]
    if qualifier not in kinds or member not in {"MIN_VALUE", "MAX_VALUE"}:
        raise UnsupportedJavaError(f"Unsupported constant {qualifier}.{member}")
    return TYPE_LIMITS[kinds[qualifier]][member == "MAX_VALUE"]


def cast_value(kind, value):
    kind = normalize_type(kind)
    if kind == "boolean":
        if not isinstance(value, bool) and not z3.is_bool(value):
            raise ExpressionError("Expected Boolean value.")
        return value
    if kind == "double":
        if type(value) in {int, float}:
            return float(value)
        if z3.is_bv(value):
            return z3.fpSignedToFP(z3.RNE(), value, z3.Float64())
        if z3.is_fp(value) and value.sort() == z3.Float64():
            return value
        raise ExpressionError("Expected an integer or binary64 value.")
    if kind not in INTEGER_TYPES:
        raise UnsupportedJavaError(f"Unsupported scalar type: {kind}")
    if isinstance(value, bool) or z3.is_bool(value):
        raise ExpressionError("Boolean cannot be converted to an integer.")
    width = {"byte": 8, "short": 16, "char": 16, "int": 32, "long": 64}[kind]
    if z3.is_bv(value):
        size = value.size()
        value = (
            z3.Extract(width - 1, 0, value)
            if size > width
            else z3.SignExt(width - size, value)
            if size < width
            else value
        )
        if width < 32:
            value = (
                z3.ZeroExt(32 - width, value) if kind == "char" else z3.SignExt(32 - width, value)
            )
        return value
    if type(value) is not int:
        raise UnsupportedJavaError("Only integral values have a Java integer encoding.")
    value %= 1 << width
    return value - (1 << width) if kind != "char" and value >= (1 << (width - 1)) else value


def _fp64(value):
    return value if z3.is_fp(value) else z3.FPVal(value, z3.Float64())


def _canonical_double_bits(value):
    nan_bits = 0x7FF8000000000000
    if z3.is_fp(value):
        return z3.If(z3.fpIsNaN(value), z3.BitVecVal(nan_bits, 64), z3.fpToIEEEBV(value))
    if math.isnan(value):
        return nan_bits
    return struct.unpack(">q", struct.pack(">d", value))[0]


def same_observation(a, b, kind):
    if kind == "double":
        if z3.is_fp(a) or z3.is_fp(b):
            return _fp64(a) == _fp64(b)
        return _canonical_double_bits(a) == _canonical_double_bits(b)
    return a == b


def _double_call(node, method, arity):
    return (
        isinstance(node, javalang.tree.MethodInvocation)
        and node.qualifier in {"Double", "java.lang.Double"}
        and node.member == method
        and len(node.arguments) == arity
        and not node.prefix_operators
        and not node.postfix_operators
        and not node.selectors
    )


def _double_compare(a, b):
    if z3.is_fp(a) or z3.is_fp(b):
        a, b = _fp64(a), _fp64(b)
        less = z3.Or(
            z3.fpLT(a, b), z3.fpIsNaN(b), z3.And(z3.fpIsZero(a), z3.fpIsZero(b), z3.fpIsNegative(a))
        )
        return z3.If(
            a == b, z3.BitVecVal(0, 32), z3.If(less, z3.BitVecVal(-1, 32), z3.BitVecVal(1, 32))
        )
    if a < b:
        return -1
    if a > b:
        return 1
    bits_a, bits_b = _canonical_double_bits(a), _canonical_double_bits(b)
    return (bits_a > bits_b) - (bits_a < bits_b)


def _double_binary(op, a, b):
    if op not in {"+", "-", "*", "/", "<", "<=", ">", ">=", "==", "!="}:
        raise UnsupportedJavaError(f"Unsupported binary64 operator: {op}")
    if z3.is_fp(a) or z3.is_fp(b):
        a, b = _fp64(a), _fp64(b)
        if op in {"==", "!="}:
            equal = z3.fpEQ(a, b)
            return z3.Not(equal) if op == "!=" else equal
        operations = {"+": z3.fpAdd, "-": z3.fpSub, "*": z3.fpMul, "/": z3.fpDiv}
        if op in operations:
            return operations[op](z3.RNE(), a, b)
    elif op == "/":
        if b == 0.0:
            if a == 0.0 or math.isnan(a):
                return math.nan
            return math.copysign(math.inf, math.copysign(1, a) * math.copysign(1, b))
        return a / b
    return _apply_binary(op, a, b)


def _leading_zeros64(value):
    if not z3.is_bv(value):
        return 64 - (value & ((1 << 64) - 1)).bit_length()
    bits = value
    count = z3.BitVecVal(0, 32)
    for step in (32, 16, 8, 4, 2, 1):
        empty = z3.Extract(63, 64 - step, bits) == 0
        count = count + z3.If(empty, z3.BitVecVal(step, 32), z3.BitVecVal(0, 32))
        bits = z3.If(empty, bits << step, bits)
    return z3.If(value == 0, z3.BitVecVal(64, 32), count)


def _int_bit_method(name, value):
    if not z3.is_bv(value):
        bits = value & 0xFFFFFFFF
        if name == "bitCount":
            return bits.bit_count()
        return cast_value("int", 1 << (bits.bit_length() - 1)) if bits else 0
    if name == "highestOneBit":
        for shift in (1, 2, 4, 8, 16):
            value = value | z3.LShR(value, shift)
        return value - z3.LShR(value, 1)
    value = value - (z3.LShR(value, 1) & 0x55555555)
    value = (value & 0x33333333) + (z3.LShR(value, 2) & 0x33333333)
    value = (value + z3.LShR(value, 4)) & 0x0F0F0F0F
    value = value + z3.LShR(value, 8)
    return (value + z3.LShR(value, 16)) & 0x3F


def _java_div(left, right):
    if z3.is_bv(left) or z3.is_bv(right):
        return left / right
    if right == 0:
        raise ZeroDivisionError("integer division by zero")
    result = abs(left) // abs(right)
    return -result if (left < 0) != (right < 0) else result


def _java_mod(left, right):
    if z3.is_bv(left) or z3.is_bv(right):
        return z3.SRem(left, right)
    return left - _java_div(left, right) * right


def _apply_binary(operator, left, right):
    if operator == "&&":
        return z3.And(left, right) if z3.is_bool(left) or z3.is_bool(right) else left and right
    if operator == "||":
        return z3.Or(left, right) if z3.is_bool(left) or z3.is_bool(right) else left or right
    if operator == "==":
        return left == right
    if operator == "!=":
        return left != right
    if operator == "<":
        return left < right
    if operator == "<=":
        return left <= right
    if operator == ">":
        return left > right
    if operator == ">=":
        return left >= right
    if operator == "+":
        return left + right
    if operator == "-":
        return left - right
    if operator == "*":
        return left * right
    if operator == "/":
        return _java_div(left, right)
    if operator == "%":
        return _java_mod(left, right)
    if operator == "&":
        return z3.And(left, right) if z3.is_bool(left) else left & right
    if operator == "|":
        return z3.Or(left, right) if z3.is_bool(left) else left | right
    if operator == "^":
        return z3.Xor(left, right) if z3.is_bool(left) else left ^ right
    if operator == "<<":
        return left << right
    if operator == ">>":
        return left >> right
    if operator == ">>>":
        return z3.LShR(left, right)
    raise UnsupportedJavaError(f"Unsupported operator: {operator}")


@dataclass
class ExpressionEngine:
    types: Mapping[str, str]
    choose: Callable[[Any], bool] | None = None
    guards: list[Any] = field(default_factory=list)
    context: Any = True

    def evaluate_text(self, text, env):
        return self.evaluate(parse_expression(text), env)

    def kind(self, node):
        if isinstance(node, javalang.tree.Literal):
            return _literal_type(node.value)
        if isinstance(node, javalang.tree.MemberReference):
            if node.qualifier in CONSTANT_CLASSES:
                return {"Long": "long", "Double": "double"}.get(node.qualifier, "int")
            return normalize_type(self.types.get(node.member, "int"))
        if isinstance(node, javalang.tree.Cast):
            return type_to_string(node.type)
        if isinstance(node, javalang.tree.BinaryOperation):
            if node.operator in {"==", "!=", "<", ">", "<=", ">=", "&&", "||"}:
                return "boolean"
            left, right = self.kind(node.operandl), self.kind(node.operandr)
            if node.operator in {"<<", ">>", ">>>"}:
                return "long" if left == "long" else "int"
            return self.promoted(left, right)
        if isinstance(node, javalang.tree.TernaryExpression):
            yes, no = self.kind(node.if_true), self.kind(node.if_false)
            if yes == no:
                return yes
            if yes in {"byte", "short", "char"} or no in {"byte", "short", "char"}:
                raise UnsupportedJavaError(
                    "Mixed narrow-type conditional expressions require Java type resolution."
                )
            return self.promoted(yes, no)
        if (
            isinstance(node, javalang.tree.MethodInvocation)
            and node.qualifier in {"Integer", "java.lang.Integer"}
            and node.member in INT_BIT_METHODS
        ):
            if len(node.arguments) != 1 or self.kind(node.arguments[0]) not in {
                "byte",
                "short",
                "char",
                "int",
            }:
                raise ExpressionError(
                    f"Integer.{node.member} requires one argument convertible to int."
                )
            return "int"
        if (
            isinstance(node, javalang.tree.MethodInvocation)
            and node.member == "numberOfLeadingZeros"
            and node.qualifier in {"Long", "java.lang.Long"}
        ):
            if len(node.arguments) != 1 or self.kind(node.arguments[0]) not in INTEGER_TYPES:
                raise ExpressionError("Long.numberOfLeadingZeros requires one integral argument.")
            return "int"
        if (
            isinstance(node, javalang.tree.MethodInvocation)
            and node.member == "sqrt"
            and node.qualifier in {"Math", "StrictMath"}
        ):
            if len(node.arguments) != 1 or self.kind(node.arguments[0]) not in INTEGER_TYPES | {
                "double"
            }:
                raise ExpressionError("Math.sqrt requires one binary64-compatible argument.")
            return "double"
        if isinstance(node, javalang.tree.MethodInvocation) and node.qualifier in {
            "Double",
            "java.lang.Double",
        }:
            methods = {
                "compare": ("int", 2),
                "isNaN": ("boolean", 1),
                "doubleToLongBits": ("long", 1),
            }
            if node.member not in methods or len(node.arguments) != methods[node.member][1]:
                raise UnsupportedJavaError(f"Unsupported Double method or arity: {node.member}")
            return methods[node.member][0]
        if isinstance(node, javalang.tree.MethodInvocation) and node.arguments:
            kind = self.kind(node.arguments[0])
            for arg in node.arguments[1:]:
                kind = self.promoted(kind, self.kind(arg))
            return kind if kind in {"long", "double"} else "int"
        raise UnsupportedJavaError(f"Cannot type expression: {type(node).__name__}")

    @staticmethod
    def promoted(left, right):
        if left == right == "boolean":
            return "boolean"
        if "boolean" in {left, right}:
            raise ExpressionError("Mixed Boolean/numeric operands.")
        if "float" in {left, right}:
            raise UnsupportedJavaError("Java binary32 arithmetic is not supported.")
        if "double" in {left, right}:
            return "double"
        return "long" if "long" in {left, right} else "int"

    def _under(self, guard, node, env):
        previous = self.context
        self.context = z3.And(previous, guard)
        try:
            return self.evaluate(node, env)
        finally:
            self.context = previous

    def evaluate(self, node, env):
        value = self._evaluate(node, env)
        if node is None or isinstance(node, (bool, int, z3.AstRef)):
            return value
        kind = self.kind(node)
        for op in reversed(getattr(node, "prefix_operators", None) or []):
            if op == "!":
                value = cast_value("boolean", value)
                value = z3.Not(value) if z3.is_bool(value) else not value
            elif op in {"-", "+", "~"}:
                if kind == "boolean":
                    raise ExpressionError(
                        "Numeric unary operators cannot be applied to Boolean values."
                    )
                kind = kind if kind in {"long", "double"} else "int"
                value = cast_value(kind, -value if op == "-" else ~value if op == "~" else value)
            else:
                raise UnsupportedJavaError(f"Unsupported unary operator: {op}")
        return value

    def _evaluate(self, node, env):
        if node is None:
            return None
        if isinstance(node, (bool, int, z3.AstRef)):
            return node
        operators = (getattr(node, "prefix_operators", None) or []) + (
            getattr(node, "postfix_operators", None) or []
        )
        if any(op in {"++", "--"} for op in operators):
            raise UnsupportedJavaError(
                "Embedded increment/decrement is not supported; use a separate statement."
            )
        if getattr(node, "selectors", None):
            raise UnsupportedJavaError("Array/object selectors are not supported.")
        if isinstance(node, javalang.tree.Literal):
            value = cast_value(self.kind(node), _literal(node.value))
        elif isinstance(node, javalang.tree.MemberReference):
            if node.qualifier in CONSTANT_CLASSES:
                value = _constant(node.qualifier, node.member)
            elif node.qualifier:
                raise UnsupportedJavaError(
                    f"Field access {node.qualifier}.{node.member} requires a heap model."
                )
            elif node.member in env:
                value = cast_value(self.kind(node), env[node.member])
            else:
                raise ExpressionError(f"Unknown or uninitialized variable '{node.member}'.")
        elif isinstance(node, javalang.tree.BinaryOperation):
            op = node.operator
            if op in {"==", "!="}:
                for call, zero in ((node.operandl, node.operandr), (node.operandr, node.operandl)):
                    if (
                        _double_call(call, "compare", 2)
                        and isinstance(zero, javalang.tree.Literal)
                        and not zero.prefix_operators
                        and not zero.postfix_operators
                        and not zero.selectors
                        and _literal_type(zero.value) in {"int", "long"}
                        and _literal(zero.value) == 0
                    ):
                        a, b = [
                            cast_value("double", self.evaluate(arg, env)) for arg in call.arguments
                        ]
                        equal = same_observation(a, b, "double")
                        if op == "==":
                            return equal
                        return z3.Not(equal) if z3.is_bool(equal) else not equal
            if (
                op in {"==", "!="}
                and _double_call(node.operandl, "doubleToLongBits", 1)
                and _double_call(node.operandr, "doubleToLongBits", 1)
            ):
                a = cast_value("double", self.evaluate(node.operandl.arguments[0], env))
                b = cast_value("double", self.evaluate(node.operandr.arguments[0], env))
                equal = same_observation(a, b, "double")
                if op == "==":
                    return equal
                return z3.Not(equal) if z3.is_bool(equal) else not equal
            left = self.evaluate(node.operandl, env)
            if op in {"&&", "||"}:
                cast_value("boolean", left)
                if isinstance(left, bool) or self.choose is not None:
                    decision = self.choose(left) if self.choose is not None else left
                    if op == "&&" and not decision:
                        return False
                    if op == "||" and decision:
                        return True
                    return cast_value("boolean", self.evaluate(node.operandr, env))
                right = self._under(left if op == "&&" else z3.Not(left), node.operandr, env)
                return _apply_binary(op, left, cast_value("boolean", right))
            right = self.evaluate(node.operandr, env)
            if op in {"<<", ">>", ">>>"}:
                kind = self.kind(node)
                left, right = cast_value(kind, left), cast_value(kind, right)
                width = 64 if kind == "long" else 32
                right = right & (width - 1)
                if op == ">>>" and not z3.is_bv(left) and not z3.is_bv(right):
                    return cast_value(kind, (left % (1 << width)) >> right)
            else:
                kind = self.promoted(self.kind(node.operandl), self.kind(node.operandr))
                if kind == "boolean" and op not in {"==", "!=", "&", "|", "^"}:
                    raise ExpressionError("Boolean operands do not support numeric operators.")
                left, right = cast_value(kind, left), cast_value(kind, right)
                if kind == "double":
                    return _double_binary(op, left, right)
            if op in {"/", "%"}:
                safe = right != 0
                if self.choose is None:
                    self.guards.append(z3.Implies(self.context, safe))
                elif not self.choose(safe):
                    raise ZeroDivisionError("integer division by zero")
            if z3.is_bv(left) and not z3.is_bv(right):
                right = z3.BitVecVal(right, left.size())
            if z3.is_bv(right) and not z3.is_bv(left):
                left = z3.BitVecVal(left, right.size())
            value = _apply_binary(op, left, right)
            return value if op in {"==", "!=", "<", ">", "<=", ">="} else cast_value(kind, value)
        elif isinstance(node, javalang.tree.TernaryExpression):
            condition = cast_value("boolean", self.evaluate(node.condition, env))
            kind = self.kind(node)
            if isinstance(condition, bool) or self.choose is not None:
                decision = self.choose(condition) if self.choose is not None else condition
                return cast_value(
                    kind, self.evaluate(node.if_true if decision else node.if_false, env)
                )
            yes = cast_value(kind, self._under(condition, node.if_true, env))
            no = cast_value(kind, self._under(z3.Not(condition), node.if_false, env))
            if kind in INTEGER_TYPES:
                width = 64 if kind == "long" else 32
                yes = z3.BitVecVal(yes, width) if isinstance(yes, int) else yes
                no = z3.BitVecVal(no, width) if isinstance(no, int) else no
            if kind == "double":
                yes, no = _fp64(yes), _fp64(no)
            return z3.If(condition, yes, no)
        elif isinstance(node, javalang.tree.Cast):
            return cast_value(type_to_string(node.type), self.evaluate(node.expression, env))
        elif isinstance(node, javalang.tree.MethodInvocation):
            full = f"{node.qualifier}.{node.member}"
            if (
                node.qualifier in {"Integer", "java.lang.Integer"}
                and node.member in INT_BIT_METHODS
            ):
                kind = self.kind(node)
                argument = cast_value(kind, self.evaluate(node.arguments[0], env))
                return _int_bit_method(node.member, argument)
            if node.qualifier in {"Double", "java.lang.Double"}:
                self.kind(node)
                args = [cast_value("double", self.evaluate(arg, env)) for arg in node.arguments]
                if node.member == "compare":
                    return _double_compare(*args)
                if node.member == "doubleToLongBits":
                    return _canonical_double_bits(args[0])
                return z3.fpIsNaN(args[0]) if z3.is_fp(args[0]) else math.isnan(args[0])
            if full in {"Long.numberOfLeadingZeros", "java.lang.Long.numberOfLeadingZeros"}:
                self.kind(node)
                return _leading_zeros64(cast_value("long", self.evaluate(node.arguments[0], env)))
            if full in {"Math.sqrt", "StrictMath.sqrt"}:
                self.kind(node)
                arg = cast_value("double", self.evaluate(node.arguments[0], env))
                if z3.is_fp(arg):
                    return z3.fpSqrt(z3.RNE(), arg)
                return math.nan if arg < 0 else math.sqrt(arg)
            if full not in {
                "Math.abs",
                "Math.min",
                "Math.max",
                "StrictMath.abs",
                "StrictMath.min",
                "StrictMath.max",
            }:
                raise UnsupportedJavaError(f"Unsupported method invocation: {full}")
            if len(node.arguments) != (1 if node.member == "abs" else 2):
                raise ExpressionError(f"Wrong arity: {full}")
            kind = self.kind(node)
            args = [cast_value(kind, self.evaluate(arg, env)) for arg in node.arguments]
            if kind == "double":
                if node.member == "abs":
                    return z3.fpAbs(args[0]) if z3.is_fp(args[0]) else abs(args[0])
                a, b = args
                if z3.is_fp(a) or z3.is_fp(b):
                    a, b = _fp64(a), _fp64(b)
                    compare = _double_compare(a, b)
                    choose_a = compare <= 0 if node.member == "min" else compare >= 0
                    return z3.If(z3.fpIsNaN(a), a, z3.If(z3.fpIsNaN(b), b, z3.If(choose_a, a, b)))
                if math.isnan(a) or math.isnan(b):
                    return math.nan
                compare = _double_compare(a, b)
                return a if (compare <= 0 if node.member == "min" else compare >= 0) else b
            if node.member == "abs":
                v = args[0]
                value = z3.If(v >= 0, v, -v) if z3.is_bv(v) else abs(v)
            else:
                a, b = args
                condition = a <= b if node.member == "min" else a >= b
                value = z3.If(condition, a, b) if z3.is_bool(condition) else a if condition else b
            value = cast_value(kind, value)
        else:
            raise UnsupportedJavaError(f"Unsupported expression: {type(node).__name__}")
        return value

    def _cast(self, kind, value):
        return cast_value(kind, value)


def type_to_string(node):
    if node is None:
        return "void"
    return str(getattr(node, "name", str(node))) + "[]" * len(
        getattr(node, "dimensions", None) or []
    )


def model_value(model, symbol, type_name):
    value = model.eval(symbol, model_completion=True)
    if z3.is_bool(value):
        return z3.is_true(value)
    if z3.is_fp_value(value):
        if value.isNaN():
            return math.nan
        bits = model.eval(z3.fpToIEEEBV(value), model_completion=True).as_long()
        return struct.unpack(">d", bits.to_bytes(8, "big"))[0]
    if z3.is_bv(value):
        raw = value.as_long()
        return (
            raw - (1 << value.size())
            if normalize_type(type_name) != "char" and raw >= (1 << (value.size() - 1))
            else raw
        )
    return str(value)


def model_as_dict(model, symbols, specs):
    return {name: model_value(model, symbol, specs[name].type) for name, symbol in symbols.items()}


def z3_text(expr):
    return str(z3.simplify(expr)) if isinstance(expr, z3.AstRef) else str(expr)

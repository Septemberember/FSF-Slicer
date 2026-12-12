from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .errors import FSFValidationError
from .executor import EXCEPTION_CODES
from .java_frontend import parse_java
from .models import FSFSpec, FunctionalScenario, VariableSpec


@dataclass(frozen=True)
class TextScenario:
    index: int
    testing: str
    defining: str
    note: str | None


def read_text_scenarios(path: str | Path) -> list[TextScenario]:
    path = Path(path)
    fields = {}
    notes = {}
    for line_number, raw in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("//"):
            match = re.fullmatch(r"//\s*D([1-9]\d*):\s*(.+)", line)
            if match:
                index = int(match[1])
                if index in notes:
                    raise FSFValidationError(f"{path.name}:{line_number}: duplicate note for D{index}.")
                notes[index] = match[2].strip()
            continue
        match = re.fullmatch(r"([TD])([1-9]\d*):\s*(\S.*)", line)
        if not match:
            raise FSFValidationError(
                f"{path.name}:{line_number}: expected Tn: predicate or Dn: outcome."
            )
        field = (match[1], int(match[2]))
        if field in fields:
            raise FSFValidationError(f"{path.name}:{line_number}: duplicate {field[0]}{field[1]}.")
        fields[field] = match[3]
    indices = sorted({index for _, index in fields})
    if not indices or indices != list(range(1, len(indices) + 1)):
        raise FSFValidationError(f"{path.name}: scenarios must be consecutively numbered from 1.")
    for index in indices:
        if ("T", index) not in fields or ("D", index) not in fields:
            raise FSFValidationError(f"{path.name}: incomplete T{index}/D{index} pair.")
    if notes.keys() - set(indices):
        raise FSFValidationError(f"{path.name}: an outcome note has no corresponding scenario.")
    return [TextScenario(i, fields["T", i], fields["D", i], notes.get(i)) for i in indices]


def load_text_spec(java_path: str | Path, fsf_path: str | Path, method: str | None = None) -> FSFSpec:
    family = read_text_scenarios(fsf_path)
    program = parse_java(java_path, method)
    if method is None:
        candidates = [
            m for m in program.class_decl.methods if m.name != "main"
        ] or program.class_decl.methods
        if len(candidates) != 1:
            raise FSFValidationError("The Java source has multiple target methods. Select one by name.")
        program.method = candidates[0]
    if any(param.varargs for param in program.method.parameters):
        raise FSFValidationError("Variable-arity Java parameters require an array model.")
    inputs = {name: VariableSpec(name, kind) for name, kind in program.parameters.items()}
    outputs = {}
    scenarios = []
    for row in family:
        defining = row.defining
        if defining == "Diverges":
            raise FSFValidationError(
                f"D{row.index}: Diverges requires a termination proof outside the outcome model."
            )
        if defining == "Exception":
            if row.note is None:
                name, kind = "raised", "boolean"
                while name in inputs:
                    name = "_" + name
                defining = name
            else:
                label = row.note if "." in row.note else f"java.lang.{row.note}"
                if label not in EXCEPTION_CODES:
                    raise FSFValidationError(
                        f"D{row.index}: unsupported exception annotation {row.note!r}."
                    )
                name, kind = "exception", "int"
                while name in inputs:
                    name = "_" + name
                defining = f"{name} == {EXCEPTION_CODES[label]}"
            outputs[name] = VariableSpec(name, kind, source="exception")
        else:
            if "return_value" in inputs or program.return_type == "void":
                raise FSFValidationError(
                    f"D{row.index}: the return-value observation is ambiguous or unavailable."
                )
            outputs["return_value"] = VariableSpec("return_value", program.return_type, source="return")
        scenarios.append(FunctionalScenario(f"T{row.index}", row.testing, defining))
    return FSFSpec(program.method_name, inputs, outputs, scenarios)

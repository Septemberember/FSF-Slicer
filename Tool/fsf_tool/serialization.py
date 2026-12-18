from __future__ import annotations

import math
from typing import Any

from .models import ScenarioResult, ValidationIssue
from .slicer import SliceResult


def scenario_to_dict(result: ScenarioResult) -> dict[str, Any]:
    return {
        "scenario_id": result.scenario_id,
        "soundness": judgment_to_dict(result.soundness),
        "completeness": judgment_to_dict(result.completeness),
        "coverage": result.coverage,
        "elapsed_ms": round(result.elapsed_ms, 3),
        "test_generation_checks": result.test_generation_checks,
        "phase_ms": dict(result.phase_ms),
        "warnings": result.warnings,
        "paths": [
            {
                "index": path.index,
                "test_case": json_witness(path.test_case),
                "path_condition": path.path_condition_text,
                "outputs": path.output_text,
                "trace": path.trace,
                "loop_iterations": path.loop_iterations,
                "truncated": path.truncated,
                "exception": path.exception,
            }
            for path in result.paths
        ],
    }


def json_witness(values):
    if values is None:
        return None

    def encode(value):
        if not isinstance(value, float) or math.isfinite(value):
            return value
        if math.isnan(value):
            return "NaN"
        return "Infinity" if value > 0 else "-Infinity"

    return {key: encode(value) for key, value in values.items()}


def judgment_to_dict(value: Any) -> dict[str, Any]:
    return {
        "status": value.status,
        "reason": value.reason,
        "counterexample": json_witness(value.counterexample),
    }


def slice_to_dict(result: SliceResult) -> dict[str, Any]:
    return {
        "scenario_id": result.scenario_id,
        "output_path": str(result.output_path) if result.output_path else None,
        "kept_nodes": len(result.kept_node_ids),
        "removed_nodes": len(result.removed_node_ids),
        "pruned_branches": len(result.pruned_branches),
        "original_metrics": result.original_metrics.as_dict(),
        "slice_metrics": result.slice_metrics.as_dict(),
        "compile_ok": result.compile_ok,
        "compile_message": result.compile_message,
        "warnings": result.warnings,
        "core_nodes": sorted(result.core_node_ids),
        "pruning_proofs": result.pruning_proofs,
        "elapsed_ms": round(result.elapsed_ms, 3),
    }


def issues_to_dict(issues: list[ValidationIssue]) -> list[dict[str, Any]]:
    return [
        {
            "severity": issue.severity,
            "code": issue.code,
            "message": issue.message,
            "counterexample": issue.counterexample,
        }
        for issue in issues
    ]

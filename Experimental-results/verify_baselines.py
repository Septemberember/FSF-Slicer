#!/usr/bin/env python3
"""Check the retained baseline records and source files offline. No Java code is run."""

import argparse
import base64
import csv
import hashlib
import json
from collections import Counter
from functools import lru_cache
from pathlib import Path


def require(condition, label):
    if not condition:
        raise ValueError(f"Inconsistent or missing evidence for {label}")


def index(path, key="task_id"):
    rows = {}
    with path.open(encoding="utf-8") as stream:
        records = csv.DictReader(stream) if path.suffix == ".csv" else map(json.loads, stream)
        for row in records:
            item = row[key]
            require(item not in rows, f"{path.name} duplicate {item}")
            rows[item] = row
    return rows


def digest(data):
    return hashlib.sha256(data).hexdigest()


@lru_cache(maxsize=None)
def source_hash(root, member):
    path = (root / member).resolve()
    require(root.resolve() in path.parents and path.suffix == ".java", member)
    value = digest(path.read_bytes())
    require(path.parent.name == value, member)
    return value


def static_rerun(folder):
    rows = index(folder / "validation/static-rerun/task-results.jsonl")
    for task, row in rows.items():
        require(row["method"] == "JavaSlicer", task)
        member = row["archived_output_member"]
        if row["comparison"] == "both_unavailable":
            require(member is None and row["fresh_source_sha256"] is None
                    and row["generation_status"] == "input_unavailable"
                    and row["compile_status"] == "not_run", task)
        else:
            require(row["comparison"] == "byte_match"
                    and row["generation_status"] == row["compile_status"] == "ok", task)
            file_hash = source_hash(folder / "reconstructed-slices", member)
            require(file_hash == row["archived_source_sha256"] == row["fresh_source_sha256"], task)
    counts = Counter(row["comparison"] for row in rows.values())
    require(counts == {"byte_match": 938, "both_unavailable": 3}, "JavaSlicer rerun totals")
    return rows, counts


def input_hash(record, types):
    def encode(value, kind):
        if kind == "double":
            return float(value).hex()
        if kind == "char" and isinstance(value, str):
            return str(ord(value))
        return str(value).lower()

    def lines(values):
        for row in values:
            require(len(row) == len(types), record["task_id"])
            yield "\t".join(encode(v, t) for v, t in zip(row, types)) + "\n"

    training = list(lines(record["training_values"]))
    held_out = list(lines(record["holdout_values"]))
    ordered = list(lines(record["all_values"]))
    require(training and held_out and set(training).isdisjoint(held_out)
            and Counter(ordered) == Counter(training + held_out), record["task_id"])
    return digest("".join(ordered).encode())


def event_link(job):
    """Rebuild the content address from the recorded JVM observer protocol."""
    events = []
    lines = job["stdout"].splitlines()
    count = job["input_count"]
    require(job["status"] == "ok" and job["exit_code"] == 0 and len(lines) == 2 * count + 1
            and lines[-1] == f"FSF_OBSERVER_V1\tDONE\t{count}", job["job_id"])
    for i in range(count):
        fields = lines[2 * i + 1].split("\t")
        require(lines[2 * i] == f"FSF_OBSERVER_V1\tSTART\t{i}"
                and fields[:3] == ["FSF_OBSERVER_V1", "RESULT", str(i)], job["job_id"])
        java_type, value, message = (base64.b64decode(v, validate=True).decode() for v in fields[4:])
        events.append(dict(index=i, kind=fields[3], type=java_type, value=value, message=message))
    data = json.dumps(events, ensure_ascii=False, separators=(",", ":")) + "\n"
    return f"events/{digest(data.encode())}.json"


def verify(root):
    dynamic = root / "FSF-Slicer-Baseline"
    static = root / "FSF-Slicer-JavaSlicer"
    replay = dynamic / "validation/cohort-replay"
    rerun, counts = static_rerun(static)
    programs = index(dynamic / "dataset/programs.csv", "program_id")
    frozen = index(dynamic / "slicer4j-inputs/frozen-inputs.jsonl")
    rebuilt = index(dynamic / "validation/v3-reconstruction/task_checks.jsonl")
    jobs = index(replay / "observer_invocations.jsonl", "job_id")
    compiled = index(replay / "source_compilations.jsonl", "source_member")
    for member, entry in compiled.items():
        require(entry["status"] == "ok" and entry["exit_code"] == 0
                and entry["source_sha256"] == Path(member).parent.name, member)
    events = {i: event_link(job) for i, job in jobs.items()}
    require(frozen.keys() == rerun.keys(), "archived task IDs")
    pairs, selected, families = set(), set(), set()

    with (replay / "paired_checks.jsonl").open(encoding="utf-8") as stream:
        for row in map(json.loads, stream):
            task, method = row["task_id"], row["method"]
            key = task, method
            require(key not in pairs and row["status"] == "matched"
                    and row["original_run_status"] == row["slice_run_status"] == "ok", key)
            pairs.add(key)
            inputs = frozen[task]
            program_id = inputs["program_id"]
            program = programs[program_id]
            require(program_id == rerun[task]["program_id"] == task.rsplit("__T", 1)[0], key)
            selected.add(program_id)
            families.add(program["family"])
            types = [p["type"] for p in inputs["parameters"]]
            typed_hash = input_hash(inputs, types)
            require(row["training_inputs"] == len(inputs["training_values"])
                    and row["holdout_inputs"] == len(inputs["holdout_values"]), key)
            original = jobs[row["original_job"]]
            sliced = jobs[row["slice_job"]]
            for job in (original, sliced):
                require(job["source_member"] in compiled and job["class_name"] == program["class_name"]
                        and job["method"] == program["method"]
                        and job["parameter_types"] == types and job["typed_input_sha256"] == typed_hash
                        and job["input_count"] == len(inputs["all_values"]), key)
            require(events[row["original_job"]] == row["original_archived_events"]
                    == events[row["slice_job"]] == row["slice_archived_events"], key)
            require(row["original_matches_archive"] is row["slice_matches_archive"]
                    is row["original_and_slice_agree"] is True, key)
            require("dataset/" + original["source_member"] == program["canonical_source"], key)
            source_hash(dynamic / "dataset", original["source_member"])
            member = sliced["source_member"]
            folder = static if method == "JavaSlicer" else dynamic
            value = source_hash(folder / "reconstructed-slices", member)
            if method == "JavaSlicer":
                require(member == rerun[task]["archived_output_member"], key)
            if method == "Slicer4J":
                entry = rebuilt[task]
                require(entry["configuration"] == method and entry["status"] == "byte_match"
                        and member == entry["archived_source"]
                        and value == entry["generated_sha256"] == entry["archived_sha256"], key)

    methods = ("FSF", "JavaSlicer", "Slicer4J")
    require(pairs == {(task, method) for task in rebuilt for method in methods}, "paired task coverage")
    require((len(rebuilt), len(selected), len(families)) == (570, 250, 56), "replay totals")
    print(f"Archived JVM replay: {len(rebuilt)} tasks x {len(methods)} methods, "
          f"{len(selected)} programs, {len(families)} families.")
    print(f"JavaSlicer rerun records: {len(rerun)} tasks, {counts['byte_match']} byte matches, "
          f"{counts['both_unavailable']} unavailable in both runs.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", nargs="?", type=Path, default=Path(__file__).resolve().parent,
                        help="Experimental-results directory (defaults to this script's directory)")
    try:
        verify(parser.parse_args().directory)
    except (KeyError, IndexError, OSError, TypeError, ValueError) as exc:
        parser.exit(1, f"Verification failed: {exc}\n")

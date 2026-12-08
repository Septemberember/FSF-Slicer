#!/usr/bin/env python3
"""Recompile the archived sources and replay the frozen paired JVM observations."""

import argparse
import base64
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
ARCHIVES = HERE.parent / "archives"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def invoke(argv):
    try:
        run = subprocess.run(
            argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        )
        return {
            "exit_code": run.returncode,
            "stdout": run.stdout,
            "stderr": run.stderr,
            "status": "ok" if run.returncode == 0 else "nonzero_exit",
        }
    except subprocess.TimeoutExpired as exc:
        def text(value):
            return value.decode("utf-8", "replace") if isinstance(value, bytes) else value or ""
        return {"exit_code": None, "stdout": text(exc.stdout), "stderr": text(exc.stderr), "status": "timeout"}
    except OSError as exc:
        return {"exit_code": None, "stdout": "", "stderr": str(exc), "status": "execution_error"}


def encode_input(value, kind):
    if kind == "boolean" and type(value) is bool:
        return str(value).lower()
    if kind == "int" and type(value) is int and -2147483648 <= value <= 2147483647:
        return str(value)
    if kind == "char":
        code = ord(value) if isinstance(value, str) and len(value) == 1 else value
        if type(code) is int and 0 <= code <= 65535:
            return str(code)
    if kind == "double" and type(value) in (int, float):
        n = float(value)
        if math.isnan(n):
            return "NaN"
        if math.isinf(n):
            return "Infinity" if n > 0 else "-Infinity"
        return n.hex()
    raise ValueError(f"invalid {kind} input: {value!r}")


def input_lines(values, types):
    if any(len(row) != len(types) for row in values):
        raise ValueError("input arity differs from signature")
    return tuple("\t".join(encode_input(value, kind) for value, kind in zip(row, types)) for row in values)


def observations(stdout, count):
    starts, done, results = [], [], []
    for line in stdout.splitlines():
        fields = line.split("\t")
        if fields[0] != "FSF_OBSERVER_V1":
            continue
        if fields[1] == "START" and len(fields) == 3:
            starts.append(int(fields[2]))
        elif fields[1] == "DONE" and len(fields) == 3:
            done.append(int(fields[2]))
        elif fields[1] == "RESULT" and len(fields) == 7:
            decoded = [base64.b64decode(value, validate=True).decode("utf-8") for value in fields[4:7]]
            results.append([int(fields[2]), fields[3], decoded[0], decoded[1]])
        else:
            raise ValueError(f"Malformed observer record: {line}")
    requests = list(range(count))
    if starts != requests or done != [count] or [result[0] for result in results] != requests:
        raise ValueError("Missing, duplicate, or unordered observer records")
    return results


def read_plan(archive, requested):
    def load(name):
        return json.loads(archive.read(name))

    tasks = {task["task_id"]: task for task in load("tasks.json")}
    programs = {program["program_id"]: program for program in load("programs.json")}
    selected = set(requested)
    unknown = selected - tasks.keys()
    if unknown:
        raise ValueError(f"Unknown archived tasks: {sorted(unknown)}")
    methods = ("FSF", "Slicer4J", "JavaSlicer")
    entries = [
        row for row in load("method-results.json")
        if row["task_id"] in selected and row["method"] in methods
    ]
    if Counter(row["task_id"] for row in entries) != {task_id: len(methods) for task_id in selected}:
        raise ValueError("The archive does not supply one record per selected task and method")
    if len({(row["task_id"], row["method"]) for row in entries}) != len(entries):
        raise ValueError("Duplicate archived task and method pair")
    sources, jobs, comparisons, expected = {}, {}, [], {}

    def add_job(member, class_name, method, types, lines):
        if member not in sources:
            data = archive.read(member)
            digest = sha256(data)
            if Path(member).parent.name != digest:
                raise ValueError(f"Source archive checksum differs: {member}")
            sources[member] = data
        key = (member, class_name, method, types, lines)
        return jobs.setdefault(key, len(jobs) + 1)

    for row in entries:
        task = tasks[row["task_id"]]
        program = programs[task["program_id"]]
        if row["generation_status"] != "ok" or row["behavior_status"] != "finite_match":
            raise ValueError(f"Non-eligible archived record: {row['task_id']} {row['method']}")
        types = tuple(parameter["type"] for parameter in task["parameters"])
        ordered = input_lines(task["all_values"], types)
        training = input_lines(task["training_values"], types)
        holdout = input_lines(task["holdout_values"], types)
        if not training or not holdout or set(training) & set(holdout) or set(training) | set(holdout) != set(ordered):
            raise ValueError(f"Invalid input partitions: {row['task_id']}")
        job_args = (program["class_name"], program["method"], types, ordered)
        original = add_job(program["canonical_file"], *job_args)
        sliced = add_job(row["reconstructed"], *job_args)
        links = (row["original_events"], row["slice_events"])
        for link in links:
            if link not in expected:
                raw = archive.read(link)
                if Path(link).stem != sha256(raw):
                    raise ValueError(f"Observation archive checksum differs: {link}")
                expected[link] = [[v[field] for field in ("index", "kind", "type", "value")] for v in json.loads(raw)]
        comparisons.append((row, original, sliced, links, len(training), len(holdout)))
    return sources, jobs, comparisons, expected


def write_json_line(stream, value):
    stream.write(json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True, help="Path to a native records archive")
    parser.add_argument("--observer", type=Path, default=ARCHIVES / "ObserveBatch.java")
    parser.add_argument("--java-home", type=Path)
    parser.add_argument("--out", required=True, type=Path, help="New output directory")
    parser.add_argument("--workers", type=int, default=min(8, os.cpu_count() or 1))
    parser.add_argument("--task", action="append", required=True, help="Archived task to replay (repeatable)")
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be positive")
    java_home = args.java_home or (Path(os.environ["JAVA_HOME"]) if os.environ.get("JAVA_HOME") else None)
    if java_home is not None:
        java, javac = (str(java_home / "bin" / name) for name in ("java", "javac"))
    else:
        java, javac = (shutil.which(name) for name in ("java", "javac"))
    if not java or not javac:
        parser.error("Java 8 JDK executables are required")
    version = invoke([java, "-version"])
    compiler_version = invoke([javac, "-version"])
    if '"1.8.' not in version["stdout"] + version["stderr"] or "javac 1.8." not in compiler_version["stdout"] + compiler_version["stderr"]:
        parser.error("Use the recorded Java 8 JDK via --java-home or JAVA_HOME")
    with ZipFile(args.archive) as archive:
        sources, jobs, comparisons, expected = read_plan(archive, args.task)
    args.out.mkdir(parents=True, exist_ok=False)
    observer_bytes = args.observer.read_bytes()

    with tempfile.TemporaryDirectory(prefix="fsf-cohort-replay-") as scratch_name:
        scratch = Path(scratch_name)
        source_path = scratch / "ObserveBatch.java"
        source_path.write_bytes(observer_bytes)
        observer = invoke([javac, "-proc:none", "-encoding", "UTF-8", "-d", str(scratch), str(source_path)])
        with (args.out / "observer_compile.json").open("w", encoding="utf-8") as stream:
            write_json_line(stream, observer)
        if observer["status"] != "ok":
            raise RuntimeError("Observer compilation failed. See observer_compile.json.")

        compile_status = {}
        compiled_folders = {}
        for index, member in enumerate(sources, 1):
            folder = scratch / "sources" / str(index)
            folder.mkdir(parents=True)
            (folder / Path(member).name).write_bytes(sources[member])
            compiled_folders[member] = folder

        def compile_source(member):
            folder = compiled_folders[member]
            result = invoke([
                javac, "-J-Xms16m", "-J-Xmx128m", "-proc:none", "-encoding", "UTF-8",
                "-d", str(folder), str(folder / Path(member).name),
            ])
            return member, {**result, "source_member": member, "source_sha256": sha256(sources[member])}

        def run_observer(job):
            (member, class_name, method, types, lines), job_id = job
            request = {
                "job_id": job_id, "source_member": member, "class_name": class_name, "method": method,
                "parameter_types": types, "input_count": len(lines),
                "typed_input_sha256": sha256(("\n".join(lines) + "\n").encode()),
            }
            if compile_status[member] != "ok":
                return request, {"status": "skipped_compile_failed", "stdout": "", "stderr": "", "exit_code": None}, None
            inputs = scratch / f"inputs-{job_id}.tsv"
            inputs.write_text("\n".join(lines) + "\n", encoding="utf-8")
            result = invoke([
                java, "-Xms16m", "-Xmx128m", "-cp", str(scratch), "ObserveBatch",
                str(compiled_folders[member]), class_name, method, ",".join(types), str(inputs),
            ])
            values = None
            if result["status"] == "ok":
                try:
                    values = observations(result["stdout"], len(lines))
                except ValueError as exc:
                    result["status"] = "invalid_observer_protocol"
                    result["validation_error"] = str(exc)
            return request, result, values

        observed, observation_status = {}, {}
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            with (args.out / "source_compilations.jsonl").open("w", encoding="utf-8") as stream:
                for index, (member, result) in enumerate(pool.map(compile_source, sources), 1):
                    compile_status[member] = result["status"]
                    write_json_line(stream, result)
                    if index % 200 == 0:
                        print(f"Compilation records {index}/{len(sources)}", flush=True)
            with (args.out / "observer_invocations.jsonl").open("w", encoding="utf-8") as stream:
                for index, (request, result, values) in enumerate(pool.map(run_observer, jobs.items()), 1):
                    job_id = request["job_id"]
                    observed[job_id] = values
                    observation_status[job_id] = result["status"]
                    write_json_line(stream, {**request, **result})
                    if index % 200 == 0:
                        print(f"JVM observation records {index}/{len(jobs)}", flush=True)

        statuses = Counter()
        with (args.out / "paired_checks.jsonl").open("w", encoding="utf-8") as stream:
            for row, original, sliced, links, training_size, holdout_size in comparisons:
                a, b = observed[original], observed[sliced]
                original_ok = a == expected[links[0]]
                slice_ok = b == expected[links[1]]
                paired_match = a is not None and b is not None and a == b
                passed = original_ok and slice_ok and paired_match
                status = "matched" if passed else "replay_discrepancy"
                statuses[status] += 1
                write_json_line(stream, {
                    "task_id": row["task_id"], "method": row["method"], "status": status,
                    "training_inputs": training_size, "holdout_inputs": holdout_size,
                    "original_job": original, "slice_job": sliced,
                    "original_run_status": observation_status[original], "slice_run_status": observation_status[sliced],
                    "original_archived_events": links[0], "slice_archived_events": links[1],
                    "original_matches_archive": original_ok, "slice_matches_archive": slice_ok,
                    "original_and_slice_agree": paired_match,
                })

    report = {
        "scope": "JVM replay of reconstructed Java and archived input vectors for the requested scenarios",
        "runtime": (version["stdout"] + version["stderr"]).strip(),
        "compiler": (compiler_version["stdout"] + compiler_version["stderr"]).strip(),
        "observer_sha256": sha256(observer_bytes),
        "archive_sha256": sha256(args.archive.read_bytes()),
        "tasks": len({row["task_id"] for row, *_ in comparisons}),
        "programs": len({row["program_id"] for row, *_ in comparisons}),
        "method_attempts": len(comparisons),
        "check_status": dict(statuses),
        "distinct_compilations": len(sources),
        "compile_status": dict(Counter(compile_status.values())),
        "distinct_jvm_invocations": len(jobs),
        "jvm_status": dict(Counter(observation_status.values())),
        "observation_fields": ["ordered_input_index", "value_or_exception_kind", "java_type", "value"],
        "replay_preserves_training_and_holdout_partitions": True,
    }
    with (args.out / "summary.json").open("w", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
    print(json.dumps(report, indent=2, ensure_ascii=False), flush=True)
    return 0 if statuses["replay_discrepancy"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

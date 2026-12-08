#!/usr/bin/env python3
"""Reconstruct the frozen Slicer4J line selections with the archived v3 adapter."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from zipfile import ZipFile

from replay_cohort import invoke, sha256, write_json_line

HERE = Path(__file__).resolve().parent
JAR_SHA256 = "7aa0a2246a20c6304e934790a6f912d8204e792c50b90fe8bcb2d1cfdd93fa48"
METHOD = "Slicer4J"
PROJECTION_VERSION = "9e32aec72b514fbf01da9cfcf6221b6b2cc1e4aef5ce2c150d16871922741f19"
IMPLEMENTATION = {
    "implementation/dataset_full_20260914/dynamic_adapter_v3/DynamicSourceProjection.java":
        "1e977617d128ff2a042344a2c171302a20f35731b973d72e15610762020c828b",
    "implementation/dataset_full_20260914/dynamic_adapter_v3/ScalarDefinitionClosure.java":
        "36583aa2c1e498c095e9d5f7d08a625025446df59006663e22ea409a0881ecce",
    "implementation/rq1_structure_experiment/CanonicalSource.java":
        "5cf17d741be43e8f8cd654c8084f610d905289332e1f56e7093c38931b4f70d6",
}


def read_plan(archive, chosen_tasks):
    def read_json(name):
        return json.loads(archive.read(name))

    selected = set(chosen_tasks)
    programs = {r["program_id"]: r for r in read_json("programs.json")}
    mappings = {}
    for record in read_json("native-mapping.json"):
        if record["method"] != METHOD:
            continue
        key = record["task_id"], record["method"]
        if key in mappings:
            raise ValueError(f"Duplicate mapping: {key}")
        mappings[key] = record

    plans, cases, source_bytes, raw_mappings = {}, [], {}, {}
    for row in read_json("method-results.json"):
        task, method = row["task_id"], row["method"]
        if task not in selected or method != METHOD:
            continue
        if row["generation_status"] != "ok" or row["behavior_status"] != "finite_match":
            raise ValueError(f"Unaccepted archived result: {task} {method}")
        program = programs[row["program_id"]]
        frozen = mappings[(task, method)]
        if frozen["projection_version"] != PROJECTION_VERSION:
            raise ValueError(f"Unexpected projection version: {task} {method}")
        source = frozen["source_input"]
        if source not in source_bytes:
            data = archive.read(source)
            if sha256(data) != frozen["source_input_sha256"] or Path(source).parent.name != sha256(data):
                raise ValueError(f"Source integrity failure: {source}")
            source_bytes[source] = data
        mapping = frozen["native_mapping"]
        if mapping not in raw_mappings:
            raw = archive.read(mapping)
            if sha256(raw) != frozen["sha256"]:
                raise ValueError(f"Native mapping integrity failure: {mapping}")
            raw_mappings[mapping] = json.loads(raw)

        lines = tuple(sorted(set(frozen["native_selected_lines"])))
        if lines != tuple(sorted(set(row["native_lines"]))):
            raise ValueError(f"Native selected lines differ: {task} {method}")
        target_method = program["method"]
        key = source, target_method, lines, mapping
        if key not in plans:
            match = [
                signature for signature in raw_mappings[mapping]
                if signature.startswith(f"<{Path(source).stem}: ")
                and re.search(r"\s" + re.escape(target_method) + r"\(", signature)
            ]
            if len(match) != 1:
                raise ValueError(f"Expected exactly one method mapping for {task} {method}: {match}")
            mapped_lines = set()
            for block in raw_mappings[mapping][match[0]].values():
                if len(block) % 2 or any(type(i) is not int for i in block[1::2]):
                    raise ValueError(f"Malformed source-line block: {mapping}")
                mapped_lines.update(i for i in block[1::2] if i > 0)
            if (not mapped_lines or not {i for i in lines if i > 0} <= mapped_lines
                    or max(mapped_lines) > len(source_bytes[source].decode("utf-8").splitlines())
                    or sorted(mapped_lines) != frozen["native_mapped_positive_lines"]):
                raise ValueError(f"Inconsistent mapped lines for {task} {method}")
            plans[key] = len(plans) + 1, tuple(sorted(mapped_lines))
        expected = row["reconstructed"]
        expected_hash = Path(expected).parent.name
        if sha256(archive.read(expected)) != expected_hash:
            raise ValueError(f"Archived slice integrity failure: {expected}")
        cases.append((task, method, plans[key][0], row["projection_mode"], expected, expected_hash))
    if {case[0] for case in cases} != selected:
        raise ValueError("The archive does not contain a usable Slicer4J result for every selected task")
    if len(cases) != len(selected):
        raise ValueError("Repeated task and method in archive")
    return plans, cases, source_bytes


def project(scratch, job, source_bytes, java, javac, classpath):
    (member, method, lines, mapping), (job_id, mapped) = job
    folder = scratch / f"job-{job_id}"
    folder.mkdir()
    source = folder / Path(member).name
    source.write_bytes(source_bytes)
    selected_file, mapped_file = folder / "selected.txt", folder / "mapped.txt"
    for file, numbers in ((selected_file, lines), (mapped_file, mapped)):
        file.write_text("".join(f"{i}\n" for i in numbers), encoding="utf-8")

    stages = {}
    record = {
        "job_id": job_id, "source_member": member, "method_name": method, "mapping_member": mapping,
        "native_selected_lines": lines, "native_mapped_positive_lines": mapped, "stages": stages,
    }

    def run(label, command):
        stages[label] = invoke(command)
        return stages[label]["status"] == "ok"

    javac_flags = [javac, "-J-Xmx256m", "-J-XX:ActiveProcessorCount=2", "-g", "--release", "8"]
    java_flags = [java, "-Xmx256m", "-XX:ActiveProcessorCount=2", "-cp", classpath]
    for mode in ("strict", "guarded"):
        dest = folder / mode / source.name
        metadata = folder / f"{mode}.json"
        if not run(
            f"{mode}_project", java_flags + ["DynamicSourceProjection", str(source), method,
             str(selected_file), str(dest), str(metadata), mode, str(mapped_file)],
        ):
            return {**record, "status": f"{mode}_projection_failed"}, None
        classes = folder / f"{mode}-classes"
        classes.mkdir()
        if run(f"{mode}_compile", javac_flags + ["-d", str(classes), str(dest)]):
            break
    else:
        return {**record, "status": "guarded_compile_failed"}, None

    canon = folder / "canonical" / source.name
    classes = folder / "canonical-classes"
    classes.mkdir()
    if not run("canonicalize", java_flags + ["CanonicalSource", str(dest), str(canon)]):
        return {**record, "status": "canonicalize_failed"}, None
    if not run("canonical_compile", javac_flags + ["-d", str(classes), str(canon)]):
        return {**record, "status": "canonical_compile_failed"}, None
    data = canon.read_bytes()
    return {**record, "status": "compiled", "projection_mode": mode, "generated_sha256": sha256(data)}, data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path, help="Path to a native records archive")
    parser.add_argument("--jsysdg-jar", required=True, type=Path, help="Frozen JavaSlicer JSysDG 1.3.1 JAR")
    parser.add_argument("--java-home", type=Path, help="JDK 17+ root; this reconstruction was rerun with JDK 26")
    parser.add_argument("--out", type=Path, required=True, help="New output directory")
    parser.add_argument("--task", action="append", required=True, help="Archived task to reconstruct (repeatable)")
    parser.add_argument("--workers", type=int, default=min(8, os.cpu_count() or 1))
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be positive")
    if sha256(args.jsysdg_jar.read_bytes()) != JAR_SHA256:
        parser.error("The supplied JSysDG JAR differs from the frozen archive binary")
    if args.java_home:
        java, javac = (str(args.java_home / "bin" / name) for name in ("java", "javac"))
    else:
        java, javac = (shutil.which(name) for name in ("java", "javac"))
    if not java or not javac:
        parser.error("JDK 17+ executables are required")
    jar = args.jsysdg_jar.resolve()
    version = invoke([java, "-version"])
    compiler = invoke([javac, "-version"])
    if version["status"] != "ok" or compiler["status"] != "ok":
        parser.error("JDK executables could not be run")

    with ZipFile(args.archive) as archive, tempfile.TemporaryDirectory(prefix="fsf-v3-rebuild-") as tmp:
        scratch = Path(tmp)
        plans, cases, source_blobs = read_plan(archive, args.task)
        java_sources = []
        for member, digest in IMPLEMENTATION.items():
            data = archive.read(member)
            if sha256(data) != digest:
                raise ValueError(f"Frozen implementation checksum differs for {member}")
            path = scratch / Path(member).name
            path.write_bytes(data)
            java_sources.append(str(path))
        args.out.mkdir(parents=True, exist_ok=False)
        build = invoke([javac, "-encoding", "UTF-8", "-cp", str(jar), "-d", str(scratch), *java_sources])
        with (args.out / "adapter_compile.json").open("w", encoding="utf-8") as stream:
            write_json_line(stream, build)
        if build["status"] != "ok":
            raise RuntimeError("Adapter compilation failed. See adapter_compile.json.")
        classpath = str(scratch) + os.pathsep + str(jar)

        def generate(job):
            return project(scratch, job, source_blobs[job[0][0]], java, javac, classpath)

        results = {}
        with ThreadPoolExecutor(max_workers=args.workers) as pool, (
            args.out / "projection_jobs.jsonl"
        ).open("w", encoding="utf-8") as logfile:
            for index, (row, data) in enumerate(pool.map(generate, plans.items()), 1):
                if data is not None:
                    location = Path("sources") / row["generated_sha256"] / Path(row["source_member"]).name
                    destination = args.out / location
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.write_bytes(data)
                    row["generated_source"] = location.as_posix()
                results[row["job_id"]] = row
                write_json_line(logfile, row)
                if index % 100 == 0:
                    print(f"Projection jobs {index}/{len(plans)}", flush=True)

    counts = Counter()
    with (args.out / "task_checks.jsonl").open("w", encoding="utf-8") as stream:
        for task, method, job_id, previous_mode, expected, expected_hash in cases:
            row = results[job_id]
            status = row["status"]
            if status == "compiled":
                status = "byte_match" if row["generated_sha256"] == expected_hash and row["projection_mode"] == previous_mode else "different_result"
            counts[status] += 1
            write_json_line(stream, {
                "task_id": task, "configuration": method, "job_id": job_id, "status": status,
                "archived_source": expected, "archived_sha256": expected_hash,
                "archived_projection_mode": previous_mode, "new_projection_mode": row.get("projection_mode"),
                "generated_source": row.get("generated_source"), "generated_sha256": row.get("generated_sha256"),
            })
    summary = {
        "scope": "Fresh v3 source projection and compilation using frozen upstream selected lines and mappings",
        "runtime": (version["stdout"] + version["stderr"]).strip(),
        "compiler": (compiler["stdout"] + compiler["stderr"]).strip(),
        "jsysdg_jar_sha256": JAR_SHA256,
        "baseline_archive_sha256": sha256(args.archive.read_bytes()),
        "projection_version": PROJECTION_VERSION,
        "distinct_projection_jobs": len(plans),
        "projection_status": dict(Counter(row["status"] for row in results.values())),
        "tasks": len({case[0] for case in cases}),
        "task_configurations": len(cases),
        "check_status": dict(counts),
    }
    with (args.out / "summary.json").open("w", encoding="utf-8") as stream:
        json.dump(summary, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
    print(json.dumps(summary, indent=2, ensure_ascii=False), flush=True)
    return 0 if counts["byte_match"] == len(cases) else 1


if __name__ == "__main__":
    sys.exit(main())

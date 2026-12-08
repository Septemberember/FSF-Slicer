import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile


PACKAGE = Path(__file__).resolve().parents[1]
TOOLS = PACKAGE / "scripts/static-native"
MANIFEST = PACKAGE / "validation/static-rerun/task-results.jsonl"
JAR_SHA256 = "7aa0a2246a20c6304e934790a6f912d8204e792c50b90fe8bcb2d1cfdd93fa48"
RESULTS_NAME = "fresh-generation-artifacts.zip"


def digest(data):
    return sha256(data).hexdigest()


def save_json(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")


def run_command(argv, log, timeout, run):
    try:
        attempt = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
        status, data = attempt.returncode, attempt.stdout
    except subprocess.TimeoutExpired as error:
        status, data = 124, (error.output or b"") + b"\nTIMEOUT\n"
    log.write_bytes(data.replace(os.fsencode(run), b"$RUN"))
    return status


def graph_summary(path):
    return {
        key: json.loads(value)
        for key, value in (line.split("=", 1) for line in path.read_text().splitlines())
    }


def run_one(key, plan, scratch, classpath, java, javac, timeout):
    job = scratch / key
    job.mkdir()
    name = plan["filename"]
    source = job / "input" / name
    source.parent.mkdir()
    source.write_bytes(plan["source"])
    raw = job / "raw" / name
    canonical = job / "canonical" / name
    graph = job / "graph"
    generation = run_command(
        [java, "-Xmx2g", "-XX:ActiveProcessorCount=2", "-cp", classpath, "FullSourceTools",
         "jsysdg", str(source), plan["target_method"], str(raw.parent), str(graph)],
        job / "generation.log", timeout, scratch,
    )
    result = {"generation_exit": generation, "generation_status": "timeout" if generation == 124 else "failed"}
    if generation or not raw.is_file():
        return result
    result.update(generation_status="ok", criterion=graph_summary(graph / "graph_summary.txt"))
    normalization = run_command(
        [java, "-XX:ActiveProcessorCount=2", "-cp", classpath, "CanonicalSource", str(raw), str(canonical)],
        job / "canonicalization.log", timeout, scratch,
    )
    result.update(canonicalization_exit=normalization, canonicalization_status="ok" if not normalization else "failed")
    if normalization or not canonical.is_file():
        return result
    compilation = run_command(
        [javac, "-J-XX:ActiveProcessorCount=2", "-g", "--release", "8", "-d", str(job / "classes"), str(canonical)],
        job / "compilation.log", timeout, scratch,
    )
    result.update(compile_exit=compilation, compile_status="ok" if not compilation else "timeout" if compilation == 124 else "failed")
    result.update(source_member=f"{key}/canonical/{name}", source_sha256=digest(canonical.read_bytes()))
    return result


def plans_and_tasks(manifest, requested):
    archived = [json.loads(line) for line in manifest.read_text().splitlines()]
    ids = {row["task_id"] for row in archived}
    unknown = set(requested or ()) - ids
    if unknown:
        raise ValueError(f"Unknown JavaSlicer task IDs: {sorted(unknown)}")
    selected = set(requested or ids)
    runs = {}
    rows = []
    fields = ("task_id", "program_id", "method", "target_method", "archived_output_member",
              "archived_generation_status", "input_status", "input_member", "input_sha256", "run_id")
    for entry in archived:
        if entry["task_id"] not in selected:
            continue
        row = {field: entry[field] for field in fields if field in entry}
        rows.append(row)
        member = row.get("input_member")
        if not member:
            continue
        source = (PACKAGE / "dataset" / member).read_bytes()
        if digest(source) != row["input_sha256"]:
            raise ValueError(f"Original source checksum differs: {member}")
        name = Path(member).name
        key = digest(json.dumps([row["input_sha256"], name, row["target_method"]]).encode())
        if row["run_id"] != key:
            raise ValueError(f"Native invocation ID differs for {row['task_id']}")
        runs.setdefault(key, {"filename": name, "target_method": row["target_method"], "source": source})
    return runs, rows


def validate_rows(rows, results, scratch, output):
    count = Counter()
    with (output / "task-results.jsonl").open("w") as stream:
        for row in rows:
            result = results.get(row["run_id"], {})
            member = row["archived_output_member"]
            fresh = result.get("source_member")
            if fresh and member:
                reference_bytes = (PACKAGE / "reconstructed-slices" / member).read_bytes()
                fresh_bytes = (scratch / fresh).read_bytes()
                matches = fresh_bytes == reference_bytes
                row["archived_source_sha256"] = digest(reference_bytes)
                result_status = "byte_match" if matches else "byte_mismatch"
            elif fresh:
                result_status = "no_archived_slice"
            elif member:
                result_status = "missing_fresh_slice"
            else:
                result_status = "both_unavailable"
            row.update(
                generation_status=result.get("generation_status", "input_unavailable"),
                compile_status=result.get("compile_status", "not_run"),
                fresh_source_member=fresh,
                fresh_source_sha256=result.get("source_sha256"),
                comparison=result_status,
            )
            stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
            count["pairs"] += 1
            count[result_status] += 1
            count["compile_" + row["compile_status"]] += 1
    return {"all": {"JavaSlicer": dict(count)}}


def run(args):
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    jar = args.jar.resolve()
    if digest(jar.read_bytes()) != JAR_SHA256:
        raise ValueError("Unexpected JSysDG 1.3.1 JAR checksum")
    runtime = subprocess.run([args.java, "-version"], capture_output=True, text=True, check=True).stderr.strip().splitlines()
    compiler = subprocess.run([args.javac, "-version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=True).stdout.strip()
    with TemporaryDirectory(prefix="fsf-static-") as temp:
        scratch = Path(temp)
        adapter = scratch / "adapter"
        adapter.mkdir()
        adapter_sources = [TOOLS / "FullSourceTools.java", TOOLS / "CanonicalSource.java"]
        adapter_code = run_command(
            [args.javac, "-cp", str(jar), "-d", str(adapter), *map(str, adapter_sources)],
            scratch / "build-adapter.log", args.timeout, scratch
        )
        if adapter_code:
            raise RuntimeError((scratch / "build-adapter.log").read_text())
        classpath = os.pathsep.join((str(adapter), str(jar)))
        jobs, rows = plans_and_tasks(args.manifest, args.task)
        print(f"Prepared {len(jobs)} distinct native invocations for {len(rows)} method-task pairs.", flush=True)
        results = {}
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = {
                pool.submit(run_one, key, jobs[key], scratch, classpath, args.java, args.javac, args.timeout): key
                for key in sorted(jobs)
            }
            for future in as_completed(futures):
                key = futures[future]
                results[key] = future.result()
                if len(results) % 50 == 0 or len(results) == len(jobs):
                    print(f"Completed {len(results)}/{len(jobs)} native invocations.", flush=True)
        totals = validate_rows(rows, results, scratch, output)
        with ZipFile(output / RESULTS_NAME, "w", compression=ZIP_DEFLATED) as archive:
            archive.write(scratch / "build-adapter.log", "build-adapter.log")
            for key in sorted(results):
                for file in sorted((scratch / key).rglob("*")):
                    if file.is_file() and file.relative_to(scratch / key).parts[0] not in {"classes", "input"}:
                        archive.write(file, file.relative_to(scratch))
                archive.writestr(f"{key}/result.json", json.dumps(results[key], indent=2) + "\n")
        summary = {
            "scope": "Requested JavaSlicer tasks" if args.task else "All archived JavaSlicer tasks",
            "criterion": "Union of native FileLineSlicingCriterion nodes at every return of the uniquely identified method, with no throw criterion.",
            "deduplication": "One native invocation per exact input SHA-256, Java filename and target method. Every task and method retains its individual reference comparison.",
            "runtime": runtime,
            "compiler": compiler,
            "compile_target": 8,
            "jsysdg_jar_sha256": JAR_SHA256,
            "adapter_sha256": {file.name: digest(file.read_bytes()) for file in adapter_sources},
            "fresh_artifacts_archive": RESULTS_NAME,
            "task_results_file": "task-results.jsonl",
            "distinct_native_invocations": len(jobs),
            "counts": totals,
        }
        save_json(output / "summary.json", summary)
    print(json.dumps(summary["counts"], sort_keys=True), flush=True)
    if any(row["comparison"] not in {"byte_match", "both_unavailable"}
           or (row["comparison"] == "byte_match" and row["compile_status"] != "ok") for row in rows):
        raise SystemExit(1)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, default=MANIFEST)
    parser.add_argument("--output", type=Path, required=True, help="New output directory")
    parser.add_argument("--jar", type=Path, default=PACKAGE / "upstream/releases/1.3.1/sdg-cli.jar")
    parser.add_argument("--java", default="java")
    parser.add_argument("--javac", default="javac")
    parser.add_argument("--task", action="append", help="Replay a named JavaSlicer task (repeatable)")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--timeout", type=int, default=40)
    run(parser.parse_args())


if __name__ == "__main__":
    main()

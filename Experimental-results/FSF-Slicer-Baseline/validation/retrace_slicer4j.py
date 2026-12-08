"""Run the archived Java 8 tracing and native Slicer4J runner in a fresh directory."""
import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import importlib.util
import json
from pathlib import Path, PurePosixPath
import sys
from zipfile import ZipFile

MODE = "Slicer4J"

def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--historical-work", required=True, type=Path,
                        help="Toolchain root with dataset_full_20260914, baseline-slicer4j, and the archived JDK")
    parser.add_argument("--archive", required=True, type=Path, help="Path to a native records archive")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--workers", type=int, default=4)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--per-category", type=int)
    scope.add_argument("--all", action="store_true", help="Trace all tasks with an archived Slicer4J run")
    return parser.parse_args()

def load_record(archive, name):
    return json.loads(archive.read(name))

def choose_tasks(available, tasks, count):
    by_category = defaultdict(list)
    for key in available:
        by_category[tasks[key]["category"]].append(key)
    selected = []
    for values in by_category.values():
        values.sort()
        selected.extend(values[:count])
    return selected

def load_original_runner(work, output):
    historical_source = work / "fsf-public" / "tool"
    sys.path.insert(0, str(historical_source))
    script = work / "dataset_full_20260914" / "run_dynamic.py"
    spec = importlib.util.spec_from_file_location("archived_native_runner", script)
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    runner.B = output
    return runner

def run_group(runner, output, cache_key, entries):
    first = entries[0]
    try:
        config = runner.setup(first["program"], first["source"], cache_key)
    except Exception as exc:
        return [{"task_id": row["task_id"], "mode": row["mode"], "status": "setup_failed", "error": str(exc)}
                for row in entries]
    results, performed = [], {}
    for row in entries:
        input_key = json.dumps(row["values"], separators=(",", ":"))
        expected = row["expected"]
        if input_key not in performed:
            folder = output / "runs" / row["mode"] / row["task_id"]
            try:
                actual = runner.native_one(row["program"], config, row["values"], folder)
                performed[input_key] = {
                    "native_lines": actual["union_lines"],
                    "observed_training_inputs": actual["observed_input_count"],
                    "record_path": folder.relative_to(output).as_posix(),
                }
            except Exception as exc:
                performed[input_key] = {"error": str(exc), "record_path": folder.relative_to(output).as_posix()}
        evidence = performed[input_key]
        if "error" in evidence:
            status = "native_failed"
        elif (evidence["native_lines"] != expected or evidence["observed_training_inputs"] != len(row["values"])):
            status = "different_observations_or_lines"
        else:
            status = "matches_archive"
        results.append({"task_id": row["task_id"], "mode": row["mode"], "status": status,
                        "archived_lines": expected, "training_count": len(row["values"]), **evidence})
    return results

def main():
    args = parse_args()
    work = args.historical_work.resolve()
    output = args.out.resolve()
    output.mkdir(parents=True, exist_ok=False)
    runner = load_original_runner(work, output)
    groups = defaultdict(list)
    with ZipFile(args.archive) as archive:
        tasks = {row["task_id"]: row for row in load_record(archive, "tasks.json")}
        programs = {row["program_id"]: row for row in load_record(archive, "programs.json")}
        mappings = {row["task_id"]: row for row in load_record(archive, "native-mapping.json") if row["method"] == MODE}
        evidence = {row["task_id"]: row for row in load_record(archive, "native-evidence.json")
                    if row["method"] == MODE and
                    (not row.get("execution_reuse_of") or row["execution_reuse_of"]["method"] == MODE)}
        available = sorted(mappings.keys() & evidence.keys())
        selected = available if args.all else choose_tasks(available, tasks, args.per_category)
        for task_id in selected:
            task = tasks[task_id]
            mapping = mappings[task_id]
            native = evidence[task_id]
            member = PurePosixPath(mapping["source_input"])
            assert len(member.parts) == 3 and member.parts[0] == "sources"
            assert mapping["native_selected_lines"] == native["union_lines"]
            source = output / "frozen-source" / member
            if not source.exists():
                source.parent.mkdir(parents=True, exist_ok=True)
                content = archive.read(member.as_posix())
                assert sha256(content).hexdigest() == mapping["source_input_sha256"]
                source.write_bytes(content)
            groups[native["cache_key"]].append({
                "task_id": task_id, "mode": MODE, "source": source, "program": programs[task["program_id"]],
                "values": task["training_values"], "expected": native["union_lines"],
            })
    assert selected
    for group in groups.values():
        assert len({(row["source"], row["program"]["method"]) for row in group}) == 1
    rows = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool, (output / "native-replay-results.jsonl").open("w") as log:
        jobs = [pool.submit(run_group, runner, output, key, items) for key, items in groups.items()]
        for job in jobs:
            for row in job.result():
                rows.append(row)
                log.write(json.dumps(row, ensure_ascii=False) + "\n")
            log.flush()
    for log_path in output.rglob("*.command.json"):
        logged = json.loads(log_path.read_text())
        logged.pop("wall_s", None)
        log_path.write_text(json.dumps(logged, ensure_ascii=False, indent=2) + "\n")
    summary = {
        "selection": "all_available_native_tasks" if args.all else "category_exemplars",
        "tasks": len(selected), "configurations": len(rows),
        "independent_trace_attempts": len({row["record_path"] for row in rows if "record_path" in row}),
        "matching_configurations": sum(row["status"] == "matches_archive" for row in rows),
        "failed_or_different": sum(row["status"] != "matches_archive" for row in rows),
    }
    (output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary))
    return 0 if not summary["failed_or_different"] else 1

if __name__ == "__main__":
    sys.exit(main())

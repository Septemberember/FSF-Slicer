"""Verify the packaged native Slicer4J archive or export one task's trace and graph."""
import argparse
import hashlib
import json
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parent


def lines(data):
    return [json.loads(line) for line in data.splitlines()]


def verify(archive, index, traces, unexecuted):
    summary = json.loads(archive.read("summary.json"))
    checked = set()
    for record in index.values():
        member = record["member"]
        if member in checked:
            continue
        data = archive.read(member)
        assert hashlib.sha256(data).hexdigest() == record["sha256"], member
        assert len(data) == record["bytes"], member
        assert member == "blobs/" + record["sha256"], member
        checked.add(member)
    for row in traces:
        assert row["raw_result"] in index
        for key in ("trace", "dynamic_graph"):
            assert index[row[key]]["sha256"] == row[key + "_sha256"]
    assert len(index) == summary["indexed_paths"]
    assert len(checked) == summary["distinct_indexed_contents"]
    assert len(traces) + len(unexecuted) == summary["attempted_task_configurations"]
    assert {n for n in archive.namelist() if n.startswith("blobs/")} == checked
    print(f"Verified {len(index)} source-index references, {len(checked)} unique objects, "
          f"{len(traces)} native traces, and {len(unexecuted)} tasks without a native run.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", help="Scenario ID to export")
    parser.add_argument("--out", type=Path, help="New directory for the trace and graph")
    args = parser.parse_args()
    if bool(args.task) != bool(args.out):
        parser.error("--task and --out must be given together")
    with zipfile.ZipFile(ROOT / "native-evidence-completion.zip") as archive:
        indexed = lines(archive.read("indexed-files.jsonl"))
        index = {row["path"]: row for row in indexed}
        assert len(indexed) == len(index)
        traces = lines(archive.read("task-traces.jsonl"))
        unexecuted = lines(archive.read("unexecuted.jsonl"))
        if args.task is None:
            verify(archive, index, traces, unexecuted)
            return
        task = next((row for row in traces if row["task_id"] == args.task), None)
        if task is None:
            parser.error("No native trace is packaged for this task")
        exports = {}
        for key in ("trace", "dynamic_graph"):
            path = task[key]
            data = archive.read(index[path]["member"])
            assert hashlib.sha256(data).hexdigest() == task[key + "_sha256"]
            exports[Path(path).name] = data
        args.out.mkdir(parents=True, exist_ok=False)
        for name, data in exports.items():
            (args.out / name).write_bytes(data)


if __name__ == "__main__":
    main()

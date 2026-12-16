from __future__ import annotations

import csv
import json
import subprocess
import tempfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path

import javalang

from fsf_tool.java_parser import parse_compilation_unit

from .constructor import construct, prepare
from .inputs import HERE, check, code_hashes, dump, read, sha

FIELDS = ("loc", "executable_statements", "cyclomatic_complexity")


def recount(path, method):
    source = path.read_text(encoding="utf-8")
    loc = len({t.position.line for t in javalang.tokenizer.tokenize(source)})
    unit = parse_compilation_unit(source)
    [target] = [m for _, m in unit.filter(javalang.tree.MethodDeclaration) if m.name == method]
    nodes = [n for _, n in target]
    kinds = Counter(type(n).__name__ for n in nodes)
    es = sum(
        kinds[k]
        for k in (
            "LocalVariableDeclaration",
            "StatementExpression",
            "ReturnStatement",
            "ThrowStatement",
            "BreakStatement",
            "ContinueStatement",
        )
    )
    cc = 1 + sum(
        kinds[k] for k in ("IfStatement", "ForStatement", "WhileStatement", "DoStatement", "CatchClause")
    )
    cc += sum(isinstance(n, javalang.tree.BinaryOperation) and n.operator in {"&&", "||"} for n in nodes)
    cc += sum(bool(n.case) for n in nodes if isinstance(n, javalang.tree.SwitchStatementCase))
    return dict(zip(FIELDS, (loc, es, cc)))


def compile_jobs(jobs, workers):
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        subprocess.run(
            ["javac", "-encoding", "UTF-8", "-d", str(tmp), str(HERE / "CompileFamilies.java")],
            check=True,
        )

        def run_chunk(idx):
            manifest = tmp / f"{idx}.tsv"
            manifest.write_text(
                "".join(f"{src}\t{classes}\n" for src, classes in jobs[idx::workers]), encoding="utf-8"
            )
            subprocess.run(
                [
                    "java",
                    "-XX:ActiveProcessorCount=1",
                    "-Xmx256m",
                    "-cp",
                    str(tmp),
                    "CompileFamilies",
                    str(manifest),
                ],
                check=True,
            )

        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(run_chunk, range(workers)))


def emit(inventory, out):
    rows, jobs = [], []
    entries = json.loads(inventory.read_text())
    for entry in entries:
        family = Path(entry["program"]).with_suffix("")
        for ix, item in enumerate(entry["scenarios"]):
            sid = f"T{item['index']}"
            program, spec, scenario = prepare(entry, inventory.parent, sid)
            filename = program.class_name + ".java"
            original = out / family / "original" / filename
            dst = out / family / "slices" / sid / filename
            if ix == 0:
                original.parent.mkdir(parents=True, exist_ok=True)
                original.write_bytes(program.path.read_bytes())
                if sha(original) != entry["java_sha256"]:
                    raise ValueError(f"original source mismatch at {original}")
                orig_metrics = recount(original, program.method_name)
                jobs.append((original, original.parent / "classes"))
            result = construct(program, spec, scenario, output_path=dst)
            if sha256(result.source.encode("utf-8")).hexdigest() != sha(dst):
                raise ValueError(f"constructor does not reproduce {dst}")
            slice_metrics = recount(dst, program.method_name)
            path = dst.relative_to(out).as_posix()
            row = dict(
                program_id=entry["program"],
                category=entry["category"],
                scenario_id=sid,
                method=program.method_name,
                java_class=program.class_name,
                raw_fsf_sha256=entry["raw_sha256"],
                original_sha256=entry["java_sha256"],
                prepared_spec_sha256=entry.get("fsf_sha256"),
                testing=item["testing"],
                defining=item["defining"],
                relative_original=original.relative_to(out).as_posix(),
                relative_slice=path,
                slice_sha256=sha(dst),
                original_metrics=orig_metrics,
                slice_metrics=slice_metrics,
                constructor_family=result.family,
                constructor_mode=result.mode,
                proofs=result.proofs,
                reason=result.reason,
            )
            rows.append(row)
            jobs.append((dst, dst.parent / "classes"))
    return rows, jobs


def finalize(rows, inventory, out, jobs):
    groups = defaultdict(list)
    by_family = defaultdict(list)
    for row in rows:
        for side, path in (("original", row["relative_original"]), ("slice", row["relative_slice"])):
            classes = (out / path).parent / "classes"
            files = sorted(classes.rglob(row["java_class"] + ".class"))
            if len(files) != 1:
                raise ValueError(f"Expected one type {row['java_class']} in {classes}")
            row[side + "_class_sha256"] = sha(files[0])
        row["state"] = "compiled"
        groups["all"].append(row)
        groups[row["category"]].append(row)
        by_family[row["program_id"]].append(row)
    for key, subset in by_family.items():
        dump(out / Path(key).with_suffix("") / "build.json", subset)
    records = out / "tasks.jsonl"
    records.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8"
    )
    with (out / "tasks.csv").open("w", newline="", encoding="utf-8") as f:
        keys = [k for k in rows[0] if k not in ("original_metrics", "slice_metrics", "proofs")]
        metrics = [f"{a}_{k}" for a in ("original", "slice") for k in FIELDS]
        writer = csv.DictWriter(f, fieldnames=keys + metrics)
        writer.writeheader()
        for row in rows:
            flat = {k: row[k] for k in keys}
            for a in ("original", "slice"):
                flat.update({f"{a}_{k}": v for k, v in row[a + "_metrics"].items()})
            writer.writerow(flat)
    summary = {}
    for label, subset in groups.items():
        stats = {}
        for k in FIELDS:
            values = [
                r["slice_metrics"][k] / r["original_metrics"][k]
                for r in subset
                if r["original_metrics"][k]
            ]
            stats[k] = dict(denominator=len(values), mean_percent=sum(values) * 100 / len(values))
        summary[label] = dict(
            tasks=len(subset),
            programs=len({r["program_id"] for r in subset}),
            identical=sum(r["slice_sha256"] == r["original_sha256"] for r in subset),
            modes=dict(Counter(r["constructor_mode"] for r in subset)),
            metrics=stats,
        )
    dump(out / "summary.json", summary)
    protocol = dict(
        inventory_sha256=sha(inventory),
        tasks=len(rows),
        java_compile_units=len(jobs),
        javac=subprocess.check_output(["javac", "-version"], text=True).strip(),
        tasks_sha256=sha(records),
        source_hashes=code_hashes(),
    )
    dump(out / "build-protocol.json", protocol)
    print(json.dumps(summary["all"], ensure_ascii=False))


def location(build, row):
    return (
        build
        / Path(row["program"]).with_suffix("")
        / "slices"
        / row["scenario"]
        / (row["name"] + ".java")
    )


def compile_all(root, build, classes):
    seen = {}
    records = {}
    classes.mkdir(exist_ok=False)
    inventory = root / "inputs/inventory.json"
    entries = {f["program"]: f for f in read(inventory)}
    with tempfile.TemporaryDirectory() as tmp:
        scratch = Path(tmp)
        units = [
            HERE / "RunJava.java",
        ]
        for row in read(root / "plan.json"):
            name = row["program"]
            tag = row["task"]
            if row["backend"] != "empty":
                guard = root / "predicates" / (tag + ".java")
                check(sha(guard) == row["predicate_sha256"], tag)
                units.append(guard)
            src = inventory.parent / entries[name]["java"]
            check(sha(src) == row["java_sha256"], name)
            dest = location(build, row)
            info = records[tag] = {}
            for label, file in [("original", src), ("slice", dest)]:
                fp = sha(file)
                pkg = "code" + fp
                if fp not in seen:
                    target = scratch / pkg / (row["name"] + ".java")
                    target.parent.mkdir()
                    data = file.read_bytes()
                    target.write_bytes(f"package {pkg};\n".encode() + data)
                    seen[fp] = target
                    units.append(target)
                info[label] = {"sha256": fp, "entry": pkg + "." + row["name"]}
        subprocess.run(
            [
                "javac",
                "-J-Xmx2g",
                "-encoding",
                "UTF-8",
                "-proc:none",
                "-d",
                str(classes),
                *map(str, units),
            ],
            check=True,
            timeout=180,
        )
    dump(classes / "classes.json", records)
    print(
        "Compiled",
        len(records),
        "pairs from",
        len(seen),
        "distinct source files.",
        flush=True,
    )

import argparse
import contextlib
import gzip
import io
import json
import math
import re
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

import export_run as ex
import verify_baselines as audit
from export_run import check, read_lines, csv_rows, digest, METRICS, PHASES, ROOT

GROUPS = ("Branched", "Sequential", "Single-path-Loop", "Multi-path-Loop", "Nested-Loop")
DOMAIN = ROOT / "Domain-verification"
JS = ROOT / "FSF-Slicer-JavaSlicer"
S4 = ROOT / "FSF-Slicer-Baseline"
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def release_files():
    root = ROOT.parent.resolve()
    manifest = root / "SHA256SUMS"
    if not manifest.exists():
        return None
    files = set()
    for item in manifest.read_text(encoding="utf-8").splitlines():
        expected, relative = item.split("  ", 1)
        path = (root / relative).resolve()
        check(path.is_relative_to(root) and path not in files, relative)
        check(path.is_file() and digest(path.read_bytes()) == expected, relative)
        files.add(path)
    return len(files)


def unpack(archive, dest):
    with ZipFile(archive) as z:
        check(len(z.namelist()) == len(set(z.namelist())), archive)
        for member in z.namelist():
            path = Path(member)
            check(not path.is_absolute() and ".." not in path.parts and "\\" not in member, member)
        z.extractall(dest)


def same(actual, expected, label):
    if isinstance(expected, (int, float)):
        check(
            isinstance(actual, (int, float))
            and math.isclose(actual, expected, rel_tol=2e-12, abs_tol=1e-12),
            (label, actual, expected),
        )
    else:
        check(actual == expected, (label, actual, expected))


def decode(c):
    value = c.findtext(NS + "v")
    kind = c.get("t", "n")
    check(kind in ("n", "str"), (kind, c.get("r")))
    return float(value) if value is not None and kind == "n" else value


def sheet(z, i):
    name = "xl/worksheets/sheet" + str(i) + ".xml"
    with z.open(name) as stream:
        for _, node in ElementTree.iterparse(stream, events=("end",)):
            if node.tag == NS + "row":
                yield [
                    (c.get("r"), decode(c), c.findtext(NS + "f")) for c in node if c.tag == NS + "c"
                ]
                node.clear()


def letter(n):
    return (letter(n // 26 - 1) if n >= 26 else "") + chr(65 + n % 26)


def raw_sheet(z, name, items):
    data = sheet(z, 1)
    headers = [cell[1] for cell in next(data)]
    fields = list(items[0])
    count = {"rq1": 9, "rq2": 4}.get(name, 0)
    check(headers[: len(fields)] == fields and len(headers) == len(fields) + count, name)
    for i, (row, item) in enumerate(zip(data, items, strict=True), 2):
        for j, (key, (ref, value, formula)) in enumerate(zip(headers, row, strict=True)):
            check(ref == letter(j) + str(i), (name, ref))
            if j < len(fields):
                check(formula is None, ref)
                expected = item[key]
            else:
                left = key.removesuffix("_ratio")
                if name == "rq1":
                    method, metric = left.split("_table2_")
                    a, b = method + "_table2_slice_" + metric, "original_" + metric
                else:
                    a, b = "slice_" + left + "_ms", "original_" + left + "_ms"
                x = letter(fields.index(a)) + str(i)
                y = letter(fields.index(b)) + str(i)
                check(formula == f'IF(OR({x}="",{y}="",{y}=0),"n.a.",{x}/{y})', ref)
                expected = item[a] / item[b] if item[b] and item[a] is not None else "n.a."
            same(value, expected, (name, ref))
    return len(fields) * len(items), count * len(items)


def task_sheet(z, totals):
    it = sheet(z, 3)
    next(it)
    for r, row in zip(totals, it, strict=True):
        expected = [
            r[k] for k in ("task_id", "run_task", "category", "program_id", "scenario_id", "trials")
        ]
        for phase in PHASES:
            expected.extend(
                [
                    r["original_" + phase + "_ms"],
                    r["slice_" + phase + "_ms"],
                    r[phase + "_ratio"] if r[phase + "_ratio"] is not None else "n.a.",
                    r["original_" + phase + "_sd_ms"] ** 2,
                    r["slice_" + phase + "_sd_ms"] ** 2,
                ]
            )
        expected.extend([r["saving_ms"], r["construction_ms"]])
        for (cell, value, formula), number in zip(row, expected, strict=True):
            check(formula, cell)
            same(value, number, cell)
    return len(totals) * 28


def table_sheet(z, name, report, dimensions, dynamic):
    cells = {key: v for row in sheet(z, 2) for key, v, f in row if f}
    answers = {}

    def put(i, numbers, start=1):
        for j, x in enumerate(numbers, start):
            answers[letter(j) + str(i)] = x

    for i, c in enumerate(GROUPS + (None,), 4):
        part = report["categories"][c] if c else report
        n = part["tasks"]
        p = part["programs"]
        values = [p, n]
        if name == "rq1":
            values.extend(
                [n / p, *[part["RQ1"]["FSF-Slicer"][k]["percent"] / 100 for k in METRICS]]
            )
        elif name == "rq2":
            values.extend(part["RQ2"][k]["ratio"] for k in PHASES)
        else:
            x = part["RQ3"]
            ok = x["definite"]
            values.extend(
                [
                    ok,
                    n - ok,
                    x["preserved"] / n,
                    x["soundness_agreements"] / ok,
                    x["completeness_agreements"] / ok,
                ]
            )
        put(i, values)
    if name == "rq1":
        for i, tool in enumerate(("Slicer4J", "JavaSlicer"), 10):
            put(
                i,
                [
                    report["programs"],
                    report["tasks"],
                    report["tasks"] / report["programs"],
                    *[report["RQ1"][tool][k]["percent"] / 100 for k in METRICS],
                ],
            )
        for i, kind in enumerate(("standard",), 15):
            group = {r["task_id"]: r for r in dynamic if r["trace_kind"] == kind}
            sizes = audit.retention(dimensions, group, "slice_")
            replayed = sum(r["replay_status"] == "replayed" for r in group.values())
            put(
                i,
                [
                    len(group),
                    replayed,
                    len(group) - replayed,
                    *[sizes[k]["percent"] / 100 for k in METRICS],
                ],
            )
    if name == "rq2":
        timing = report["RQ2"]
        for i, k in enumerate(PHASES, 13):
            part = timing[k]
            put(
                i,
                [
                    part["original_ms"],
                    part["original_pooled_sd_ms"],
                    part["slice_ms"],
                    part["slice_pooled_sd_ms"],
                    part["n"],
                    report["tasks"] - part["n"],
                ],
            )
        put(
            19,
            [
                audit.REPEATS * report["tasks"],
                timing["saving_ms"],
                timing["mean_task_reduction_pct"] / 100,
                timing["construction_ms"],
            ],
            0,
        )
    if name == "rq3":
        expanded = report["domain_follow_up"]
        for i, k in enumerate(
            ("functional_relation_verified", "exception_event_verified", "divergence_verified"), 13
        ):
            put(i, [expanded["expanded_status"].get(k, 0)])
        put(16, [expanded["tasks"]])
    check(answers.keys() == cells.keys(), (name, answers.keys() ^ cells.keys()))
    for k, v in answers.items():
        same(cells[k], v, (name, k))
    return len(answers)


def verify_views(folder, report):
    measurements = formulas = 0
    dimensions = audit.index("task_manifest.csv")
    dynamic = csv_rows(S4 / "current_inputs.csv")
    for name, src in (
        ("rq1", "rq1"),
        ("rq2", "timing_raw"),
        ("rq3", "rq3"),
        ("experiment_task_mapping", "experiment_task_mapping"),
        ("diagnostics_22", "diagnostics_22"),
    ):
        items = read_lines(folder / (src + ".jsonl"))
        with ZipFile(ROOT / (name + ".xlsx")) as z:
            check(z.testzip() is None, name)
            check(
                not any(
                    re.search("externalLinks|vbaProject|comments", x, re.I) for x in z.namelist()
                ),
                name,
            )
            raw, n = raw_sheet(z, name, items)
            measurements += raw
            formulas += n
            if name.startswith("rq"):
                formulas += table_sheet(z, name, report, dimensions, dynamic)
            if name == "rq2":
                formulas += task_sheet(z, list(ex.task_times(items)))
    return dict(data_cells=measurements, formula_cells=formulas)


def verify_run(study, out):
    protocol = json.loads((study / "runs/protocol.json").read_bytes())
    check(protocol["inventory_sha256"] == audit.sha(study / "inputs/inventory.json"), "Inventory")
    check(protocol["repeats"] == audit.REPEATS and protocol["tasks"] == 740, "Trial count")
    for i, t in zip(
        json.loads((study / "plan.json").read_bytes()),
        read_lines(study / "build/tasks.jsonl"),
        strict=True,
    ):
        check(
            audit.sha(study / "build" / t["relative_slice"]) == t["slice_sha256"], t["program_id"]
        )
        check(
            audit.sha(study / "build" / t["relative_original"]) == t["original_sha256"],
            t["program_id"],
        )
        check(i["method"] == t["method"] and i["name"] == t["java_class"], i["task"])
    out.mkdir()
    with contextlib.redirect_stdout(io.StringIO()):
        ex.export(study, None, out, DOMAIN)
    for filename in (
        "timing_raw.jsonl",
        "clock_routes.csv.gz",
        "verdicts.jsonl",
        "program_manifest.csv",
        "task_manifest.csv",
    ):
        a = (out / filename).read_bytes()
        b = (ROOT / filename).read_bytes()
        if filename.endswith(".gz"):
            a, b = gzip.decompress(a), gzip.decompress(b)
        check(a == b, filename)


def solve():
    import z3

    summary = Counter()

    def query(text, expected, label):
        solver = z3.Solver()
        solver.set(timeout=120000, random_seed=0)
        solver.from_string(text)
        actual = str(solver.check())
        check(actual == expected, (label, expected, actual))
        summary[actual] += 1

    with ZipFile(DOMAIN / "queries.zip") as z:
        for row in csv_rows(DOMAIN / "queries.csv"):
            raw = z.read(row["file"])
            check(digest(raw) == row["sha256"], row["file"])
            query(raw.decode(), row["status"], row["file"])
    with ZipFile(DOMAIN / "partition.zip") as z:
        for r in map(json.loads, z.open("queries.jsonl")):
            query(r["query"], r["status"], r["program"])
    query((DOMAIN / "block_equivalence.smt2").read_text(), "unsat", "Integer block count")
    return summary


def recount(study, temp):
    sys.path.insert(0, str(ROOT.parent / "Tool"))
    from fsf_tool.corpus.compile import recount as measure

    totals = Counter()
    for m in read_lines(study / "build/tasks.jsonl"):
        for key in ("original", "slice"):
            expected = m[key + "_metrics"]
            src = (
                ROOT.parent / "FSF-Slicer-Dataset" / m["program_id"]
                if key == "original"
                else study / "build" / m["relative_slice"]
            )
            check(measure(src, m["method"]) == expected, src)
            totals[key] += 1
    specs = audit.index("program_manifest.csv", "program_id")
    tasks = audit.index("task_manifest.csv")
    for archive, table, prefix in (
        (JS / "JavaSlicer.zip", JS / "tasks.csv", "default_slice_"),
        (JS / "JavaSlicer-extended.zip", JS / "tasks.csv", "extended_slice_"),
        (S4 / "Slicer4J.zip", S4 / "current_inputs.csv", "slice_"),
    ):
        with ZipFile(archive) as z:
            files = {p.split("/")[0]: p for p in z.namelist()}
            path = temp / "Recount.java"
            for row in csv_rows(table):
                p = specs[tasks[row["task_id"]]["program_id"]]
                path.write_bytes(z.read(files[row["baseline_task"]]))
                expected = {k: int(row[prefix + k]) for k in METRICS}
                check(measure(path, p["method"]) == expected, (archive.name, row["baseline_task"]))
                totals[archive.stem] += 1
    return totals


def check_examples():
    stored = {}
    allowed = {}
    reached = {}
    for row in audit.records("Examples/jvm.csv.gz"):
        variant, x = int(row["row"]), int(row["x"])
        group = (variant, row["route"])
        key = group + (x,)
        check(
            variant in range(1, 5)
            and row["route"] in ("original", "sliced")
            and -20 <= x <= 784
            and key not in stored,
            key,
        )
        if x <= 0:
            actual, options = -1, {-1}
        else:
            actual = next(n for n in range(1, 11) if sum(j**3 for j in range(1, n + 1)) >= x)
            options = set()
            for n in range(-1, 11):
                low, high = ((n - 1) * n // 2) ** 2, (n * (n + 1) // 2) ** 2
                if (low < x or (low == x and variant in (2, 4))) and (
                    x < high or (x == high and variant in (1, 2))
                ):
                    options.add(n)
            allowed.setdefault(group, set()).update(options)
            reached.setdefault(group, set()).add(actual)
        check(int(row["returned"]) == int(row["listing3"]) == actual, key)
        check(int(row["permitted_mask_shift_1"]) == sum(1 << (n + 1) for n in options), key)
        stored[key] = (actual, options)
    check(len(stored) == 4 * 2 * 805, "Example input coverage")
    observed = set()
    for row in audit.records("Examples/table1.csv"):
        key = int(row["row"]), row["route"]
        check(key in allowed and key not in observed, key)
        observed.add(key)
        bad = [x for x in range(1, 785) if stored[key + (x,)][0] not in stored[key + (x,)][1]]
        missing = sorted(allowed[key] - reached[key])
        check(
            json.loads(row["unsound_inputs"]) == bad and json.loads(row["missing"]) == missing, key
        )
        check(
            json.loads(row["permitted"]) == sorted(allowed[key])
            and json.loads(row["reached"]) == sorted(reached[key]),
            key,
        )
        check(
            row["soundness"] == ("unsound" if bad else "sound")
            and row["completeness"] == ("incomplete" if missing else "complete"),
            key,
        )
    check(observed == allowed.keys(), "Example verdicts")
    tests = set()
    for row in audit.records("Examples/sample-inputs.csv"):
        key = int(row["row"]), row["route"], int(row["x"])
        check(
            key not in tests and stored[key][0] == int(row["listing3"]) == int(row["observed"]), key
        )
        tests.add(key)
    check(len(tests) == 64, "Sample replays")
    return dict(jvm_calls=len(stored), judgments=len(observed), sample_checks=len(tests))


def check_diagnostics():
    tasks = audit.index("task_manifest.csv", "run_task")
    verdicts = audit.index("verdicts.jsonl", "run_task")
    full = audit.index("Domain-verification/full_range.csv", "run_task")
    stored = audit.index("Domain-verification/checks.csv", "run_task")
    check(tasks.keys() == verdicts.keys(), "Task IDs")
    check(full.keys() == stored.keys(), "Integer cases")
    for t, m in tasks.items():
        v = verdicts[t]
        check(m["task_id"] == v["task_id"], t)
        check(
            (v["reason"] == "EMPTY_T_WITHIN_BOUNDS") == (t in stored) == (m["backend"] == "empty"),
            t,
        )
        if t not in stored:
            continue
        b, c = full[t], stored[t]
        check(
            b["program"] == c["program"] and b["scenario"] == c["scenario"] == m["scenario_id"], t
        )
        check(int(c["minimum_radius"]) > int(c["radius"]), t)
        check(int(b["minimum"]) == -(2**31) and int(b["maximum"]) == 2**31 - 1, t)
        definite = [
            b[s + "_soundness"] in ("sound", "unsound")
            and b[s + "_completeness"] in ("complete", "incomplete")
            for s in ex.SIDES
        ]
        if all(definite):
            agree = all(
                b["original_" + k] == b["slice_" + k] for k in ("soundness", "completeness")
            )
            expected = "definite_match" if agree else "definite_mismatch"
        else:
            expected = "one_definite" if any(definite) else "both_inconclusive"
        check(b["pair"] == expected, t)
    return dict(full_range=Counter(q["pair"] for q in full.values()))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--solve", action="store_true")
    parser.add_argument("--recount", action="store_true")
    args = parser.parse_args()
    verified = release_files()
    report = json.loads(
        subprocess.check_output(
            [sys.executable, "-B", ROOT / "verify_baselines.py", "--by-category"]
        )
    )
    with tempfile.TemporaryDirectory() as work:
        base = Path(work)
        study = base / "study"
        unpack(ROOT / "run_evidence.zip", study)
        verify_run(study, base / "export")
        results = verify_views(base / "export", report)
        results["examples"] = check_examples()
        results["diagnostics"] = check_diagnostics()
        if verified is not None:
            results["files_verified"] = verified
        if args.recount:
            results["source_counts"] = recount(study, base)
        if args.solve:
            results["solver_checks"] = solve()
        print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()

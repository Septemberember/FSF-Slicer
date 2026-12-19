import argparse
import csv
import gzip
import itertools
import json
import math
import random
import shutil
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import run_baselines as rb

SEED = 19012027
SIDES = ("original", "fsf", "javaslicer", "javaslicer_extended", "slicer4j")


def norm(values, kinds):
    return tuple(
        ("NaN" if v == "NaN" else float(v).hex()) if k == "double" else v
        for v, k in zip(values, kinds, strict=True)
    )


def candidates(p, seen, bounds):
    rng = random.Random(SEED + int(p["task"][4:]))
    kinds = tuple(p["params"].values())
    if p["backend"] in ("empty", "ieee_nan"):
        return
    limits = []
    for name, k in p["params"].items():
        lo, hi = bounds[name][1:]
        if k == "boolean":
            lo, hi = 0, 1
        if p["backend"] == "finite":
            lo, hi = p["ranges"][name]
        limits.append((lo, hi))

    def sample():
        for _ in range(2048):
            v = []
            for kind, (lo, hi) in zip(kinds, limits):
                if kind == "boolean":
                    v.append(bool(rng.getrandbits(1)))
                elif kind == "double":
                    v.append(rng.uniform(lo, hi))
                else:
                    v.append(rng.randint(lo, hi))
            yield v

    if "double" not in kinds and math.prod(hi - lo + 1 for lo, hi in limits) <= 2048:
        points = list(
            itertools.product(
                *[
                    ([False, True] if k == "boolean" else range(lo, hi + 1))
                    for k, (lo, hi) in zip(kinds, limits)
                ]
            )
        )
        rng.shuffle(points)
    else:
        points = sample()
    for v in points:
        key = norm(v, kinds)
        if key not in seen:
            seen.add(key)
            yield v


def load_targets(job, archives, tmp):
    m, p, n, f, sc, orig, fsf = job
    key = m["baseline_task"] + "/" + p["name"] + ".java"
    targets = []
    for data in [orig.read_bytes(), fsf.read_bytes(), *(z.read(key) for z in archives)]:
        package = "src" + rb.digest(data)
        file = tmp / package / (p["name"] + ".java")
        if not file.exists():
            file.parent.mkdir()
            file.write_bytes(("package " + package + ";\n").encode() + data)
        targets.append(package + "." + p["name"])
    return targets


def driver(job, targets, points, tmp):
    m, p, n, f, sc, orig, fsf = job
    tag = p["task"]
    ret = rb.parse_java(orig, p["method"]).return_type
    code = rb.wrapper({**p, "backend": "sample"}, sc, ret, [], targets)
    code = code.replace("if (__t) __s +=", "if (!__t) return; accepted++; __s +=")
    code = code[: code.index(" static void all()")]
    conversions = {
        "int": "Integer.parseInt",
        "char": "(char)Integer.parseInt",
        "double": "Double.parseDouble",
        "boolean": "Boolean.parseBoolean",
    }
    args = "".join("," + conversions[k] + f"(v[{i}])" for i, k in enumerate(p["params"].values()))
    (tmp / tag).write_text("".join(" ".join(str(v).lower() for v in vs) + "\n" for vs in points))
    return (
        code
        + f"""
    static int accepted=0;
    static void all()throws Exception{{
        int i=0;
        for(String s:java.nio.file.Files.readAllLines(java.nio.file.Path.of("{tag}"))){{
            String[] v=s.split(" ");
            go(""+(i++){args});
            if(accepted>=96)break;
        }}
    }}
}}"""
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--study", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--baselines", type=Path)
    args = parser.parse_args()
    static = args.baselines or rb.STATIC
    projected = args.baselines or rb.DYNAMIC
    args.out.mkdir(parents=True, exist_ok=False)
    jobs = rb.load(args.study.resolve())
    meta = rb.index(rb.readcsv(rb.HERE / "program_manifest.csv"), "program_id")
    exclude = defaultdict(set)
    plans = {p["task"]: p for m, p, *_ in jobs.values()}
    with gzip.open(projected / "observations.csv.gz", "rt") as f:
        for r in csv.DictReader(f):
            tag = r["run_task"]
            ps = plans[tag]["params"]
            values = json.loads(r["arguments"])
            exclude[tag].add(norm([values[k] for k in ps], tuple(ps.values())))
    with tempfile.TemporaryDirectory() as work, ZipFile(
        static / "JavaSlicer.zip"
    ) as standard, ZipFile(static / "JavaSlicer-extended.zip") as extended, ZipFile(
        projected / "Slicer4J.zip"
    ) as dynamic:
        tmp = Path(work)
        methods = []
        selected = {}
        blocks = []
        for job in jobs.values():
            m, p, n, f, sc, orig, fsf = job
            tag = p["task"]
            bounds = json.loads(meta[m["program_id"]]["typed_bounds"])
            points = list(candidates(p, set(exclude[tag]), bounds))
            if not points:
                continue
            selected[tag] = points
            methods.append(tag + ".all();")
            targets = load_targets(job, (standard, extended, dynamic), tmp)
            blocks.append(driver(job, targets, points, tmp))
        script = (
            "class RunAll { static void run(){ try{"
            + "".join(methods)
            + "}catch(Exception e){throw new RuntimeException(e);}}}\n"
        )
        (tmp / "RunAll.java").write_text(script + "\n".join(blocks))
        shutil.copyfile(rb.AUX / "SpecProbe.java", tmp / "SpecProbe.java")
        rb.compile_all(tmp)
        result = rb.run(
            ["java", "-XX:ActiveProcessorCount=2", "-Xmx1g", "-cp", ".", "SpecProbe"],
            tmp,
            timeout=240,
            text=True,
            stdout=subprocess.PIPE,
        )
    out = []
    counts = Counter()
    used = set()
    tested = Counter()
    for line in result.stdout.splitlines():
        tag, i, condition, *data = line.split("\t")
        rb.require(condition == "true" and len(data) == 2 * len(SIDES), (tag, i, condition))
        values = selected[tag][int(i)]
        ps = plans[tag]["params"]
        check = norm(values, tuple(ps.values()))
        rb.require(check not in exclude[tag] and (tag, check) not in used, tag)
        used.add((tag, check))
        tested[tag] += 1
        row = dict(
            run_task=tag, arguments=rb.compact(dict(zip(ps, values, strict=True))), T=condition
        )
        for k, name in enumerate(SIDES):
            row[name], row["D_" + name] = data[k * 2 : k * 2 + 2]
            counts[name + "_differences"] += row[name] != row["original"]
            counts[name + "_D_failures"] += row["D_" + name] != "true"
        out.append(row)
    rb.writecsv(args.out / "fresh_observations.csv.gz", out)
    report = dict(
        seed=SEED,
        proposals=2048,
        cap=96,
        eligible_tasks=len(selected),
        observed_tasks=len(tested),
        observations=len(out),
        **counts,
    )
    (args.out / "fresh_summary.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()

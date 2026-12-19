import argparse
import csv
import gzip
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
STATIC = HERE / "FSF-Slicer-JavaSlicer"
DYNAMIC = HERE / "FSF-Slicer-Baseline"
AUX = DYNAMIC / "validation"
JAR = STATIC / "upstream/releases/1.3.1/sdg-cli.jar"
DATA = ROOT / "FSF-Slicer-Dataset"
sys.path.insert(0, str(ROOT / "Tool"))
from fsf_tool.corpus.compile import recount
from fsf_tool.java_frontend import parse_java
from fsf_tool.dataset import read_text_scenarios


def require(ok, key):
    if not ok:
        raise ValueError(key)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def sha(path):
    return digest(path.read_bytes())


def jsonl(path):
    with path.open(encoding="utf-8") as f:
        return [json.loads(s) for s in f]


def readcsv(path):
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def index(rows, field):
    x = {r[field]: r for r in rows}
    require(len(x) == len(rows), field)
    return x


def writecsv(path, rows):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "wt", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def run(command, folder, timeout=300, **kwargs):
    return subprocess.run(
        [str(x) for x in command], cwd=folder, check=True, timeout=timeout, **kwargs
    )


def compile_all(folder):
    sources = sorted(str(f.relative_to(folder)) for f in folder.rglob("*.java"))
    (folder / "units").write_text("\n".join(sources), encoding="utf-8")
    run(
        [
            "javac",
            "-J-XX:ActiveProcessorCount=2",
            "-proc:none",
            "-encoding",
            "UTF-8",
            "-d",
            ".",
            "@units",
        ],
        folder,
    )


def tsv(path, rows):
    path.write_text("".join("\t".join(map(str, r)) + "\n" for r in rows), encoding="utf-8")


def literal(v, tp):
    if tp == "boolean" and type(v) is bool:
        return str(v).lower()
    if tp == "char" and type(v) is int and (0 <= v < 65536):
        return f"(char){v}"
    if tp == "int" and type(v) is int and (-(2**31) <= v < 2**31):
        return str(v)
    if tp == "double":
        return "Double.NaN" if v == "NaN" else float(v).hex()
    raise TypeError((v, tp))


def compact(value):
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


def samples(study, r, frozen, expanded):
    points = {}

    def add(values, source):
        args = {
            n: ("NaN" if type(x) is float and math.isnan(x) else x)
            for n, x in zip(r["params"], values, strict=True)
        }
        points.setdefault(compact(args), []).append(source)

    for part in ("training", "holdout"):
        for ix, point in enumerate(frozen[part + "_values"]):
            add(point, f"{part}.{ix}")
    for side in ("original", "slice"):
        path = study / "runs" / r["task"] / (side + ".json.gz")
        data = json.loads(gzip.decompress(path.read_bytes()))
        for ix, witness in enumerate(data["evidence"].get("witnesses", [])):
            add([witness["input"][n] for n in r["params"]], f"{side}.{ix}")
    for ix, point in enumerate(expanded):
        require(point.keys() == r["params"].keys(), r["task"])
        add([point[n] for n in r["params"]], f"expanded.{ix}")
    return [(json.loads(key), "+".join(tags)) for key, tags in points.items()]


def wrapper(r, sc, ret, points, targets):
    tag, params = r["task"], r["params"]
    args = ",".join(params)
    decl = ",".join(f"{tp} {n}" for n, tp in params.items())
    comma = "," if params else ""
    define = ""
    if sc.defining == "Exception":
        judge = f"__err=={sc.note}.class" if sc.note else "__err!=null"
    elif sc.defining != "Diverges":
        define = f"static boolean D({decl}{comma}{ret} return_value) {{ return ({sc.defining}); }}"
        judge = f"__err==null && D({args}{comma}({ret})__v)"
    run = ""
    if sc.defining != "Diverges":
        sides = [
            f"SpecProbe.side(() -> {target}.{r['method']}({args}), (__v,__err) -> {judge})"
            for target in targets
        ]
        run = 'if (__t) __s += "\\t" + ' + ' + "\\t" + '.join(sides) + ";"
    jobs = []
    for i, (point, _) in enumerate(points):
        values = ",".join(literal(point[n], tp) for n, tp in params.items())
        jobs.append(f'go("{i}"{comma}{values});')
    if r["backend"] == "finite":
        require(set(params.values()) == {"int"}, tag)
        loops = "".join(
            f"for(int {n}={r['ranges'][n][0]};{n}<={r['ranges'][n][1]};++{n})" for n in params
        )
        jobs.append(
            f'{loops} if(T({args})){{go("grid"+java.util.Arrays.toString(new int[]{{{args}}}),{args});return;}}'
        )
    return f"""
class {tag} {{
 static boolean T({decl}) {{return ({sc.testing});}}
 {define}
 static void go(String __i{comma}{decl}) {{
    String __s="{tag}\\t"+__i+"\\t";
    boolean __t;
    try {{__t=T({args});}}
    catch(RuntimeException ex) {{SpecProbe.log.println(__s+"error:"+ex.getClass().getName());return;}}
    __s+=__t;
    {run}
    SpecProbe.log.println(__s);
 }}
 static void all() {{ {" ".join(jobs)} }}
}}"""


def evidence(tasks, inputs, native):
    with ZipFile(DYNAMIC / "native_evidence.zip") as z:
        expected = set()
        for t in tasks:
            row = native[t]
            training = inputs[t]["training_values"]
            require(row["training_sha256"] == digest(json.dumps(training).encode()), t)
            data = {}
            for name, checksum in row["sha256"].items():
                key = t + "/" + name
                content = z.read(key)
                expected.add(key)
                require(digest(content) == checksum, key)
                data[name] = content
            lines = sorted(
                {
                    int(x.rsplit(":", 1)[-1])
                    for x in data["slice.log"].decode().splitlines()
                    if x.startswith(row["class_name"] + ":")
                }
            )
            calls = sum(
                b":LINENO:7:FILE:Driver:" in x and b"void println(java.lang.Object)" in x
                for x in data["trace.log_icdg.log"].splitlines()
            )
            require(calls == row["training"] == len(training) and lines == row["native_lines"], t)
        require(set(z.namelist()) == expected and len(z.namelist()) == len(expected), "Trace files")


def load(study):
    inputs = index(jsonl(DYNAMIC / "slicer4j-inputs/frozen-inputs.jsonl"), "task_id")
    native = index(jsonl(DYNAMIC / "native.jsonl"), "baseline_task")
    manifest = index(readcsv(HERE / "task_manifest.csv"), "baseline_task")
    programs = index(readcsv(HERE / "program_manifest.csv"), "program_id")
    jobs = {}
    for p, b in zip(
        json.loads((study / "plan.json").read_bytes()),
        jsonl(study / "build/tasks.jsonl"),
        strict=True,
    ):
        tag = p["task"]
        t = "__".join((*Path(p["program"]).parts[:2], p["scenario"]))
        require(t not in jobs, t)
        m = manifest[t]
        spec = programs[m["program_id"]]
        f = inputs[t]
        n = native[t]
        original = DATA / p["program"]
        raw = original.with_suffix(".fsf.txt")
        sliced = study / "build" / b["relative_slice"]
        require(p["program"] == b["program_id"] and original == ROOT / spec["java_file"], t)
        require(
            raw == ROOT / spec["fsf_file"]
            and p["scenario"] == m["scenario_id"] == b["scenario_id"],
            t,
        )
        require(m["run_task"] == tag and n["class_name"] == p["name"], t)
        require(
            sha(original)
            == p["java_sha256"]
            == b["original_sha256"]
            == spec["release_java_sha256"],
            t,
        )
        require(sha(raw) == p["raw_sha256"] == b["raw_fsf_sha256"] == spec["spec_sha256"], t)
        require(sha(sliced) == b["slice_sha256"] == m["release_slice_sha256"], t)
        require(f["parameters"] == [dict(name=k, type=v) for k, v in p["params"].items()], t)
        require(n["method"] == p["method"] == b["method"], t)
        (sc,) = [s for s in read_text_scenarios(raw) if p["scenario"] == f"T{s.index}"]
        require((sc.testing, sc.defining) == (b["testing"], b["defining"]), t)
        require(sc.defining != "Diverges" and n["trace_kind"] == "standard", t)
        jobs[t] = (m, p, n, f, sc, original, sliced)
    require(jobs.keys() == inputs.keys() == native.keys() == manifest.keys(), "Task set")
    evidence(jobs, inputs, native)
    return jobs


def build_adapters(temp):
    run(
        [
            "javac",
            "-proc:none",
            "-cp",
            JAR,
            "-encoding",
            "UTF-8",
            "-d",
            temp,
            *sorted((STATIC / "scripts").glob("*.java")),
            AUX / "TraceProjection.java",
        ],
        temp,
    )
    return [
        "java",
        "-XX:ActiveProcessorCount=2",
        "-Xmx3g",
        "-cp",
        os.pathsep.join((str(temp), str(JAR))),
    ]


def static_jobs(jobs, cmd, temp, out):
    grouped = {}
    for m, p, n, f, sc, original, sliced in jobs.values():
        grouped[m["program_id"]] = (original, p["method"], out / "static" / m["program_id"])
    path = temp / "static.tsv"
    tsv(path, grouped.values())
    run(cmd + ["CheckReturns", path], temp, timeout=600)
    print(len(grouped), "all-return graphs generated", flush=True)
    for m, p, n, f, sc, orig, fsf in jobs.values():
        place = out / "static" / m["program_id"]
        require(sha(place / "input.java") == n["normalized_sha256"], p["program"])
        require(
            sha(place / "JSysDG-canonical.java")
            == sha(place / "JSysDG-direct-canonical.java")
            == sha(place / "JSysDG-union-canonical.java"),
            p["program"],
        )


def training(jobs, cmd, temp, out):
    work = temp / "train"
    work.mkdir()
    plans = {}
    executors = []
    calls = []
    for t, (m, p, n, f, sc, orig, fsf) in jobs.items():
        prog = m["program_id"]
        name = "training." + prog.replace("-", "")
        normalized = out / "static" / prog / "input.java"
        instrumented = work / ("program" + prog) / (p["name"] + ".java")
        plans[prog] = (normalized, p["method"], instrumented, name)
        tag = p["task"]
        routes = []
        if n["trace_kind"] == "standard":
            for vector in f["training_values"]:
                args = ",".join(
                    literal(x, k) for x, k in zip(vector, p["params"].values(), strict=True)
                )
                routes.append(
                    f"try{{{name}.{p['name']}.{p['method']}({args});}}catch(Exception failure){{}}"
                )
        executors.append(
            "static void "
            + tag
            + "(){"
            + "".join(routes)
            + 'audit.BranchLog.flush("'
            + tag
            + '");}'
        )
        calls.append(tag + "();")
    tsv(temp / "watch.tsv", plans.values())
    run(cmd + ["TraceProjection", "watch", temp / "watch.tsv"], temp)
    shutil.copyfile(AUX / "BranchLog.java", work / "BranchLog.java")
    (work / "Observe.java").write_text(
        "class Observe { public static void main(String[] args){"
        + "".join(calls)
        + "}"
        + "\n".join(executors)
        + "}",
        encoding="utf-8",
    )
    compile_all(work)
    data = run(
        ["java", "-XX:ActiveProcessorCount=2", "-cp", ".", "Observe"],
        work,
        timeout=120,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    masks = dict(
        line.split("\t", 1) for line in data.stderr.splitlines() if line.startswith("Task")
    )
    require(len(masks) == len(jobs), "Training masks")
    return masks


def project(jobs, cmd, temp, out, masks):
    plan = []
    for t, (m, p, n, f, sc, orig, fsf) in jobs.items():
        normalized = out / "static" / m["program_id"] / "input.java"
        dest = out / "dynamic" / p["task"] / orig.name
        plan.append(
            (
                normalized,
                p["method"],
                dest,
                ",".join(map(str, n["native_lines"])),
                masks[p["task"]],
                t,
            )
        )
    tsv(temp / "projection.tsv", plan)
    receipt = out / "projection.tsv"
    run(cmd + ["TraceProjection", "project", temp / "projection.tsv", receipt], temp)
    records = {}
    for line in receipt.read_text().splitlines():
        b, folds, removed = line.split("\t")
        records[b] = dict(
            folded_controls=int(folds),
            removed_statements=int(removed),
            training_branches=masks[jobs[b][1]["task"]],
        )
    require(jobs.keys() == records.keys(), "Projection coverage")
    print(len(records), "dynamic projections generated", flush=True)
    return records


def candidates(out, job):
    m, p, n, f, sc, original, fsf = job
    static = out / "static" / m["program_id"]
    return {
        "original": original,
        "fsf": fsf,
        "javaslicer": static / "JSysDG-canonical.java",
        "javaslicer_extended": static / "restored-canonical.java",
        "slicer4j": out / "dynamic" / p["task"] / original.name,
    }


def replay(study, jobs, work, out, domains):
    work.mkdir()
    extra = defaultdict(list)
    for row in readcsv(domains / "observations.csv"):
        extra[row["run_task"]].append(json.loads(row["input"]))
    require(
        set(extra) == {v[1]["task"] for v in jobs.values() if v[1]["backend"] == "empty"},
        "Expanded replay coverage",
    )
    tests = {}
    wrappers = []
    methods = []
    for t, job in jobs.items():
        m, p, n, f, sc, original, fsf = job
        targets = []
        for side, src in candidates(out, job).items():
            key = "subject" + sha(src)
            file = work / key / (p["name"] + ".java")
            if not file.is_file():
                file.parent.mkdir(exist_ok=True)
                file.write_bytes(("package " + key + ";\n").encode() + src.read_bytes())
            targets.append(key + "." + p["name"])
        points = samples(study, p, f, extra.get(p["task"], ()))
        ret = parse_java(original, p["method"]).return_type
        wrappers.append(wrapper(p, sc, ret, points, targets))
        methods.append(p["task"] + ".all();")
        tests[p["task"]] = (t, p, sc, points)
    (work / "RunAll.java").write_text(
        "class RunAll { static void run(){" + "".join(methods) + "}}\n" + "\n".join(wrappers),
        encoding="utf-8",
    )
    shutil.copyfile(AUX / "SpecProbe.java", work / "SpecProbe.java")
    compile_all(work)
    print(len(jobs), "sets of original and sliced classes compiled", flush=True)
    protocol = work / "records"
    with protocol.open("w", encoding="utf-8") as log:
        run(
            ["java", "-XX:ActiveProcessorCount=2", "-Xmx1g", "-cp", ".", "SpecProbe"],
            work,
            stdout=log,
            timeout=300,
        )
    allrows = defaultdict(list)
    for line in protocol.read_text().splitlines():
        r, i, cond, *outputs = line.split("\t")
        t, p, sc, points = tests[r]
        require(cond == "true", (t, i, cond))
        if i.startswith("grid"):
            point = dict(zip(p["params"], json.loads(i[4:]), strict=True))
            label = "first_grid"
        else:
            point, label = points[int(i)]
        entry = dict(run_task=r, source=label, arguments=compact(point), T=cond)
        names = list(candidates(out, jobs[t]))
        require(len(outputs) == (0 if sc.defining == "Diverges" else 2 * len(names)), (r, i))
        for j, side in enumerate(names):
            entry[side] = outputs[2 * j] if outputs else ""
            entry["D_" + side] = outputs[2 * j + 1] if outputs else ""
        allrows[t].append(entry)
    require(jobs.keys() == allrows.keys(), "Replay task coverage")
    for tag, (t, p, sc, points) in tests.items():
        require(len(allrows[t]) == len(points) + int(p["backend"] == "finite"), t)
    writecsv(out / "observations.csv.gz", [x for rows in allrows.values() for x in rows])
    return allrows


def values(metrics, prefix):
    return {prefix + k: v for k, v in metrics.items()}


def facts(rows, name):
    observed = [x for x in rows if x[name] != ""]
    result = {"tested": len(observed), "differences": "", "D_failures": ""}
    if observed:
        result.update(
            differences=sum(x["original"] != x[name] for x in observed),
            D_failures=sum(x["D_" + name] != "true" for x in observed),
        )
    for group in ("training", "holdout", "extra"):
        pairs = [x for x in observed if partition(x) == group]
        result[group + "_tested"] = len(pairs)
        result[group + "_differences"] = (
            sum(x["original"] != x[name] for x in pairs) if pairs else ""
        )
    return result


def partition(row):
    part = row["source"].split(".")[0]
    return part if part in ("training", "holdout") else "extra"


def save_results(jobs, receipts, allrows, out):
    static = []
    dynamic = []
    counts = Counter()
    for t, job in jobs.items():
        m, p, n, f, sc, orig, fsf = job
        tag = p["task"]
        ids = dict(task_id=m["task_id"], run_task=tag, baseline_task=t)
        place = out / "static" / m["program_id"]
        graph = dict(line.split("=", 1) for line in (place / "JSysDG.txt").read_text().splitlines())
        s = dict(
            **ids,
            return_sites=graph["returns"],
            seeds=graph["seeds"],
            slice_nodes=graph["slice_nodes"],
            extended_sites=graph["lost_sites"],
            normalized_sha256=sha(place / "input.java"),
            direct_sha256=sha(place / "JSysDG-direct-canonical.java"),
            union_sha256=sha(place / "JSysDG-union-canonical.java"),
            graph_vertices=graph["vertices"],
            graph_edges=graph["edges"],
            per_site_nodes=graph["per_site_nodes"],
        )
        d = dict(
            **ids,
            training=n["training"],
            holdout=n["holdout"],
            trace_kind=n["trace_kind"],
            native_lines=",".join(map(str, n["native_lines"])),
            projection="compiled",
            **receipts[t],
        )
        src = candidates(out, job)
        observed = allrows[t]
        for side, alias in [("javaslicer", "default"), ("javaslicer_extended", "extended")]:
            metrics = recount(src[side], p["method"])
            s[alias + "_compile_status"] = "compiled"
            s[alias + "_slice_sha256"] = sha(src[side])
            s.update(values(metrics, alias + "_slice_"))
            s.update(values(facts(observed, side), alias + "_"))
        d["slice_sha256"] = sha(src["slicer4j"])
        d.update(values(recount(src["slicer4j"], p["method"]), "slice_"))
        d.update(facts(observed, "slicer4j"))
        d.update(values(facts(observed, "fsf"), "fsf_"))
        require(d["tested"] > 0, t)
        d["replay_status"] = "replayed"
        d["original_D_failures"] = facts(observed, "original")["D_failures"]
        for row in observed:
            if row["original"]:
                counts["observations"] += 1
                for side in src:
                    counts[side + "_differences"] += int(row[side] != row["original"])
        static.append(s)
        dynamic.append(d)
    writecsv(out / "tasks.csv", static)
    writecsv(out / "current_inputs.csv", dynamic)
    for tool, side in [
        ("JavaSlicer", "javaslicer"),
        ("JavaSlicer-extended", "javaslicer_extended"),
        ("Slicer4J", "slicer4j"),
    ]:
        with ZipFile(out / (tool + ".zip"), "w", ZIP_DEFLATED, compresslevel=9) as archive:
            for t, job in jobs.items():
                src = candidates(out, job)[side]
                archive.writestr(t + "/" + job[1]["name"] + ".java", src.read_bytes())
    print(json.dumps(dict(counts), indent=2))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--study", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--domains", type=Path, default=HERE / "Domain-verification")
    args = parser.parse_args()
    study = args.study.resolve()
    out = args.out.resolve()
    jobs = load(study)
    out.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory() as tmp:
        temp = Path(tmp).resolve()
        cmd = build_adapters(temp)
        static_jobs(jobs, cmd, temp, out)
        masks = training(jobs, cmd, temp, out)
        receipts = project(jobs, cmd, temp, out, masks)
        observations = replay(study, jobs, temp / "tests", out, args.domains.resolve())
        save_results(jobs, receipts, observations, out)


if __name__ == "__main__":
    main()

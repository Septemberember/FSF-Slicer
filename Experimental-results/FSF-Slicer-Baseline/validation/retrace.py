from pathlib import Path
import json
import os
import signal
import sys
import subprocess
import time
import tempfile
import argparse
import hashlib
from concurrent.futures import ThreadPoolExecutor
from zipfile import ZipFile, ZIP_DEFLATED
from threading import Lock


MAIN = "ca.ubc.ece.resess.slicer.dynamic.slicer4j.Slicer"
B = S4 = CP = JAVA8 = LOGGER = None


def load(p):
    return json.loads(Path(p).read_text())


def save(p, x):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(x, ensure_ascii=False, indent=2))


def command(args, folder, name, timeout=40, max_bytes=16 * 1024 * 1024):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    args = [str(x) for x in args]
    log = folder / (name + ".log")
    start = time.monotonic()
    reason = None
    with log.open("wb") as out:
        p = subprocess.Popen(
            args, stdout=out, stderr=subprocess.STDOUT, cwd=folder, start_new_session=True
        )
        while p.poll() is None:
            if time.monotonic() - start > timeout:
                reason = "timeout"
            elif log.stat().st_size > max_bytes:
                reason = "log_budget_exceeded"
            if reason:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait()
                break
            time.sleep(0.05)
    save(
        folder / (name + ".command.json"),
        dict(
            argv=args,
            exit_code=p.returncode,
            status=reason or "completed",
            wall_s=time.monotonic() - start,
            timeout_s=timeout,
            max_log_bytes=max_bytes,
        ),
    )
    if p.returncode or reason:
        with log.open("rb") as f:
            f.seek(max(0, log.stat().st_size - 1600))
            tail = f.read().decode(errors="replace")
        raise RuntimeError((reason or "exit_" + str(p.returncode)) + ": " + tail)
    return log


def setup(p, src, key):
    folder = B / "dynamic_cache" / key
    folder.mkdir(parents=True, exist_ok=True)
    resultfile = folder / "setup.json"
    if resultfile.exists():
        r = load(resultfile)
        if r["status"] == "ok":
            return r
        raise RuntimeError(r.get("error", "Cached instrumentation failure"))
    r = dict(key=key, status="not_run", source=str(src))
    try:
        driver = driver_text(p)
        h = folder / "Driver.java"
        h.write_text(driver)
        command(
            [
                "javac",
                "-J-XX:ActiveProcessorCount=1",
                "-proc:none",
                "-g",
                "--release",
                "8",
                "-d",
                folder / "classes",
                src,
                h,
            ],
            folder,
            "compile",
        )
        jar = folder / "program.jar"
        command(["jar", "cf", jar, "-C", folder / "classes", "."], folder, "jar")
        out = folder / "instrumented"
        command(
            [
                JAVA8,
                "-XX:ActiveProcessorCount=2",
                "-XX:TieredStopAtLevel=1",
                "-Xmx2g",
                "-cp",
                CP,
                MAIN,
                "-m",
                "i",
                "-j",
                jar,
                "-o",
                str(out) + "/",
                "-sl",
                out / "static_log.log",
                "-lc",
                LOGGER,
            ],
            folder,
            "instrument",
            120,
        )
        check((out / "program_i.jar").exists() and (out / "static-log.log").exists(), key)
        r.update(
            status="ok",
            jar=str(jar),
            instrumented=str(out / "program_i.jar"),
            static_log=str(out / "static-log.log"),
        )
    except Exception as ex:
        r.update(status="setup_failed", error=str(ex))
    save(resultfile, r)
    if r["status"] != "ok":
        raise RuntimeError(r["error"])
    return r


def native_one(p, config, values, folder):
    sets = []
    for i, batch in enumerate([values]):
        case = folder / "batch"
        args = [
            str(v).lower()
            if isinstance(v, bool)
            else str(int(v))
            if t["type"] == "char"
            else str(v)
            for vs in batch
            for v, t in zip(vs, p["parameters"])
        ]
        argspec = [JAVA8, "-XX:ActiveProcessorCount=2", "-Xmx2g"]
        argspec.append("-XX:TieredStopAtLevel=1")
        cp = config["instrumented"]
        raw = command(
            argspec + ["-cp", cp, "Driver", *args],
            case,
            "execution",
            45,
            16 * 1024 * 1024,
        )
        trace = []
        for line in raw.read_text(errors="replace").splitlines():
            if "SLICING" in line:
                if "FIELD" in line and trace:
                    trace.pop()
                trace.append(line)
        if not trace:
            raise RuntimeError("No dynamic trace reaches the return observation")
        tf = case / "trace.log"
        tf.write_text("\n".join(trace) + "\n")
        (case / "static-log.log").write_bytes(Path(config["static_log"]).read_bytes())
        command(
            [
                JAVA8,
                "-XX:ActiveProcessorCount=2",
                "-XX:TieredStopAtLevel=1",
                "-Xmx2g",
                "-cp",
                CP,
                MAIN,
                "-m",
                "s",
                "-j",
                config["jar"],
                "-t",
                tf,
                "-o",
                str(case) + "/",
                "-sl",
                config["static_log"],
                "-sd",
                S4 / "models/summariesManual",
                "-tw",
                S4 / "models/EasyTaintWrapperSource.txt",
                "-sp",
                "Driver:7",
            ],
            case,
            "slice_process",
            180,
            256 * 1024 * 1024,
        )
        icdg = case / "trace.log_icdg.log"
        observed = sum(
            ":LINENO:7:FILE:Driver:" in line and "void println(java.lang.Object)" in line
            for line in icdg.read_text(errors="replace").splitlines()
        )
        if observed != len(batch):
            raise RuntimeError(
                "Observation count mismatch: expected "
                + str(len(batch))
                + ", traced "
                + str(observed)
            )
        lines = []
        for line in (case / "slice.log").read_text().splitlines():
            if line.startswith(p["class_name"] + ":"):
                try:
                    lines.append(int(line.rsplit(":", 1)[1]))
                except ValueError:
                    pass
        if not lines:
            raise RuntimeError("Native slice has no mapped target source lines")
        sets.append(sorted(set(lines)))
    return dict(
        union_lines=sets[0],
        observed_input_count=observed,
        requested_input_count=len(values),
        observation_criterion="Driver:7, all dynamic occurrences in one continuous trace",
    )


def driver_text(p):
    pars = []
    for i, v in enumerate(p["parameters"]):
        t = v["type"]
        a = f"args[caseIndex + {i}]"
        pars.append(
            "Boolean.parseBoolean(" + a + ")"
            if t == "boolean"
            else (
                "(char)Integer.parseInt(" + a + ")"
                if t == "char"
                else (
                    "Double.parseDouble(" + a + ")"
                    if t == "double"
                    else "Integer.parseInt(" + a + ")"
                )
            )
        )
    receiver = p["class_name"] if p.get("static", True) else "(new " + p["class_name"] + "())"
    limit = "args.length" if pars else "1"
    driver = (
        "public class Driver {\n public static void main(String[] args) {\n  for (int caseIndex = 0; caseIndex < "
        + limit
        + "; caseIndex += "
        + str(max(1, len(pars)))
        + ") {\n   Object observed;\n   try { observed = "
        + receiver
        + "."
        + p["method"]
        + "("
        + ", ".join(pars)
        + '); }\n   catch (Throwable ex) { observed = "EXCEPTION:" + ex.getClass().getName(); }\n   System.out.println(observed);\n  }\n }\n}\n'
    )
    return driver


HERE = Path(__file__).resolve().parent
BASE = HERE.parent
ROOT = BASE.parent.parent
RUNTIME = BASE / "runtime"
STATIC = BASE.parent / "FSF-Slicer-JavaSlicer"
LOCKS = {}


def check(ok, key):
    if not ok:
        raise ValueError(key)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def sha(path):
    return digest(path.read_bytes())


def records(path, key):
    rows = [json.loads(x) for x in path.read_bytes().splitlines()]
    table = {r[key]: r for r in rows}
    check(len(rows) == len(table), path.name)
    return table


def normalize(entries):
    sources = {}
    for n in entries:
        key = n["program_id"]
        category, directory = key.split("__")
        src = ROOT / "FSF-Slicer-Dataset" / category / directory / (directory + ".java")
        if not src.exists():
            (src,) = src.parent.glob("*.java")
        target = B / key / (n["class_name"] + ".java")
        sources[key] = (src, target)
    jar = STATIC / "upstream/releases/1.3.1/sdg-cli.jar"
    src = B / "Normalize.java"
    src.write_text(
        """import com.github.javaparser.StaticJavaParser;
import com.github.javaparser.ast.Node;
import java.nio.file.*;
class Normalize {
 public static void main(String[] args) throws Exception {
  StaticJavaParser.getConfiguration().setAttributeComments(false);
  for (String row:Files.readAllLines(Path.of(args[0]))) {
   var fields=row.split("\\t");
   var target=Path.of(fields[1]);
   var cu=StaticJavaParser.parse(Path.of(fields[0]));
   cu.getAllContainedComments().forEach(Node::remove);
   cu.removeComment();
   Files.createDirectories(target.getParent());
   Files.writeString(target,cu.toString());
  }
 }
}"""
    )
    plan = B / "sources.tsv"
    plan.write_text("".join(f"{a}\t{b}\n" for a, b in sources.values()))
    subprocess.run(["java", "-cp", str(jar), str(src), str(plan)], check=True, timeout=120)
    for n in entries:
        check(sha(sources[n["program_id"]][1]) == n["normalized_sha256"], n["program_id"])
    return sources


def process(n, f, source, out):
    task = n["baseline_task"]
    kind = n["trace_kind"]
    local = B / "trials" / task
    local.mkdir(parents=True)
    p = dict(class_name=n["class_name"], method=n["method"], parameters=f["parameters"])
    train = f["training_values"]
    check(digest(json.dumps(train).encode()) == n["training_sha256"], task)
    check(digest(driver_text(p).encode()) == n["sha256"]["Driver.java"], task)
    check(kind == "standard", task)
    with LOCKS[n["program_id"]]:
        cfg = setup(p, source, sha(source))
    result = native_one(p, cfg, train, local)
    expected = n["native_lines"]
    files = ["trace.log", "trace.log_icdg.log", "static-log.log", "slice.log"]
    content = {name: (local / "batch" / name).read_bytes() for name in files}
    content["Driver.java"] = driver_text(p).encode()
    with ZipFile(out / (task + ".zip"), "x", compression=ZIP_DEFLATED) as z:
        for key, value in content.items():
            z.writestr(key, value)
    hashes = {k: digest(v) for k, v in content.items()}
    ret = dict(
        baseline_task=task,
        trace_kind=kind,
        native_lines=result["union_lines"],
        training=len(train),
        training_sha256=n["training_sha256"],
        matched=result["union_lines"] == expected,
        normalized_sha256=n["normalized_sha256"],
        sha256=hashes,
    )
    return ret


def main():
    global B, S4, CP, JAVA8, LOGGER, LOCKS
    parser = argparse.ArgumentParser()
    parser.add_argument("--java8-home", type=Path, default=os.getenv("JAVA8_HOME"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--task", action="append")
    args = parser.parse_args()
    if args.workers < 1 or args.java8_home is None:
        parser.error("Use a positive worker count and set JAVA8_HOME.")
    JAVA8 = args.java8_home.resolve() / "bin/java"
    version = subprocess.check_output([str(JAVA8), "-version"], stderr=subprocess.STDOUT, text=True)
    check('version "1.8.' in version, "Java 8 required for Slicer4J")
    jar = (
        Path(os.environ.get("SLICER4J_JAR", RUNTIME / "slicer4j-jar-with-dependencies.jar"))
        .expanduser()
        .resolve()
    )
    if not jar.is_file():
        parser.error("Set SLICER4J_JAR to the Slicer4J JAR with dependencies.")
    if sha(jar) != "4c091e20f4cf87057b329a9b032513e4f08103b9930bb4764ed913abc08cf5dd":
        print("Slicer4J checksum differs from the archived trace generator.", file=sys.stderr)
    CP = str(jar)
    LOGGER = RUNTIME / "DynamicSlicingLogger.jar"
    rows = records(BASE / "native.jsonl", "baseline_task")
    frozen = records(BASE / "slicer4j-inputs/frozen-inputs.jsonl", "task_id")
    check(rows.keys() == frozen.keys(), "Task coverage")
    items = list(rows.values()) if not args.task else [rows[t] for t in args.task]
    check(len({r["baseline_task"] for r in items}) == len(items), "Repeated task")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="native-") as tmp:
        B = S4 = Path(tmp)
        with ZipFile(RUNTIME / "models.zip") as z:
            z.extractall(B)
        sources = normalize(items)
        LOCKS = {k: Lock() for k in sources}
        save(
            out / "protocol.json",
            dict(
                java8=version.splitlines()[0],
                workers=args.workers,
                criterion="Driver:7",
                tasks=len(items),
                runtime_sha256=sha(Path(CP)),
                logger_sha256=sha(LOGGER),
                model_sha256=sha(RUNTIME / "models.zip"),
                adapter_sha256=sha(Path(__file__)),
            ),
        )

        def execute(n):
            t = n["baseline_task"]
            try:
                return process(n, frozen[t], sources[n["program_id"]][1], out)
            except Exception as e:
                (out / (t + ".err")).write_text(str(e))
                return dict(baseline_task=t, matched=False, error=type(e).__name__)

        failures = 0
        with (
            ThreadPoolExecutor(max_workers=args.workers) as pool,
            (out / "results.jsonl").open("x") as log,
        ):
            for i, r in enumerate(pool.map(execute, items), 1):
                print(json.dumps(r, separators=(",", ":")), file=log, flush=True)
                failures += int(not r["matched"])
                if i % 20 == 0 or i == len(items) or not r["matched"]:
                    print(i, len(items), "unmatched", failures, flush=True)
        check(failures == 0, f"{failures} unmatched tasks")


if __name__ == "__main__":
    main()

import base64
import csv
import gzip
import hashlib
import json
import math
import re
import subprocess
import tempfile
from pathlib import Path

from fsf_tool.corpus.inputs import check, sha
from fsf_tool.dataset import read_text_scenarios
from fsf_tool.java_frontend import parse_java


def literal(v, tp):
    if tp == "boolean" and type(v) is bool:
        return str(v).lower()
    if tp == "char" and type(v) is int and 0 <= v <= 65535:
        return "(char)" + str(v)
    if tp == "int" and type(v) is int and -(2**31) <= v < 2**31:
        return str(v)
    if tp == "double" and type(v) in (int, float):
        return "Double.NaN" if math.isnan(v) else float(v).hex()
    raise ValueError((v, tp))


def location(tmp, source, expected, p):
    data = source.read_bytes()
    check(hashlib.sha256(data).hexdigest() == expected, str(source))
    package = "test" + expected
    dest = tmp / package / (p["name"] + ".java")
    if not dest.exists():
        dest.parent.mkdir(exist_ok=True)
        dest.write_bytes(("package " + package + ";\n").encode() + data)
    return package + "." + p["name"] + "." + p["method"]


def driver(tmp, dataset, study, p, b, expanded):
    tag = p["task"]
    check(
        re.fullmatch("Task[0-9]+", tag)
        and p["program"] == b["program_id"]
        and p["scenario"] == b["scenario_id"],
        tag,
    )
    original = dataset / p["program"]
    spec = original.with_suffix(".fsf.txt")
    check(
        sha(spec) == p["raw_sha256"] == b["raw_fsf_sha256"]
        and p["java_sha256"] == b["original_sha256"],
        tag,
    )
    a = location(tmp, original, p["java_sha256"], p)
    s = location(tmp, study / "build" / b["relative_slice"], b["slice_sha256"], p)
    (sc,) = [x for x in read_text_scenarios(spec) if "T" + str(x.index) == p["scenario"]]
    check((sc.testing, sc.defining) == (b["testing"], b["defining"]), tag)
    params = p["params"]
    decl = ",".join(t + " " + n for n, t in params.items())
    args = ",".join(params)
    display = ",".join(("(int)" if t == "char" else "") + n for n, t in params.items())
    ret = parse_java(original, p["method"]).return_type
    if sc.defining == "Exception":
        accepted = "__e==" + sc.note + ".class" if sc.note else "__e!=null"
        predicate = ""
    else:
        accepted = "__e==null && defined(" + args + ("," if params else "") + "(" + ret + ")__v)"
        predicate = f"static boolean defined({decl}{',' if params else ''}{ret} return_value){{return ({sc.defining});}}"
    point = None
    if p["backend"] == "finite":
        check(set(params.values()) == {"int"}, tag)
        loops = "".join(
            f"for(int {n}={p['ranges'][n][0]};{n}<={p['ranges'][n][1]};++{n})" for n in params
        )
        call = loops + f" if(test({args})){{pair({args});return;}} throw new AssertionError();"
    else:
        if p["backend"] == "empty":
            point = expanded[tag]
        else:
            with gzip.open(study / "runs" / tag / "original.json.gz") as f:
                evidence = json.load(f)["evidence"]
            point = next(x["input"] for x in evidence["witnesses"] if x["condition_holds"])
        check(point.keys() == params.keys(), tag)
        call = "pair(" + ",".join(literal(point[k], t) for k, t in params.items()) + ");"
    return f"""
class Check{tag} {{
 static boolean test({decl}){{return ({sc.testing});}}
 {predicate}
 static void run(){{{call}}}
 static void pair({decl}){{
   if(!test({args}))throw new AssertionError("{tag}");
   String __input=java.util.Arrays.toString(new Object[]{{{display}}});
   String __a=AllInputs.side(()->{a}({args}), (__v,__e)->{accepted});
   String __b=AllInputs.side(()->{s}({args}), (__v,__e)->{accepted});
   AllInputs.stream.println("{tag}\\t"+__input+"\\t"+__a+"\\t"+__b);
 }}
}}"""


def execute(tmp, methods, tags):
    code = (
        """
class AllInputs {
 static final java.io.PrintStream stream=System.out;
 interface Subject { Object execute() throws Exception; }
 interface Outcome { boolean check(Object value,Class<?> failure); }
 static String side(Subject s,Outcome d){
    Object v=null;
    Class<?> err=null;
    try { v=s.execute(); } catch(Exception e){err=e.getClass();}
    String condition;
    try {condition=Boolean.toString(d.check(v,err));}
    catch(RuntimeException e){condition="error:"+e.getClass().getName();}
    String result;
    if(err!=null) result="throw:"+err.getName();
    else if(v instanceof String r) result="b64:"+java.util.Base64.getEncoder().encodeToString(r.getBytes(java.nio.charset.StandardCharsets.UTF_8));
    else if(v instanceof Character c) result=Integer.toString(c);
    else result=String.valueOf(v);
    return result+"\\t"+condition;
 }
 public static void main(String[] args){
    System.setOut(new java.io.PrintStream(java.io.OutputStream.nullOutputStream()));
 """
        + "".join("Check" + t + ".run();" for t in tags)
        + "}}\n"
        + "\n".join(methods)
    )
    (tmp / "AllInputs.java").write_text(code, encoding="utf-8")
    (tmp / "sources").write_text(
        "\n".join(sorted(p.relative_to(tmp).as_posix() for p in tmp.rglob("*.java")))
    )
    subprocess.run(
        [
            "javac",
            "-J-XX:ActiveProcessorCount=2",
            "-proc:none",
            "-encoding",
            "UTF-8",
            "-d",
            ".",
            "@sources",
        ],
        cwd=tmp,
        timeout=240,
        check=True,
    )
    return subprocess.check_output(
        ["java", "-XX:ActiveProcessorCount=2", "-cp", ".", "AllInputs"],
        cwd=tmp,
        timeout=240,
        text=True,
    ).splitlines()


def verify(dataset, study, domains, output):
    plans = json.loads((study / "plan.json").read_bytes())
    builds = list(map(json.loads, (study / "build/tasks.jsonl").read_bytes().splitlines()))
    file = domains / "witnesses.jsonl"
    witnesses = (
        {row["run_task"]: row["input"] for row in map(json.loads, file.read_bytes().splitlines())}
        if file.exists()
        else {}
    )
    check(
        {p["task"] for p in plans if p["backend"] == "empty"} == witnesses.keys(),
        "Expanded domain inputs",
    )
    with tempfile.TemporaryDirectory() as raw:
        tmp = Path(raw)
        methods = [
            driver(tmp, dataset, study, p, b, witnesses) for p, b in zip(plans, builds, strict=True)
        ]
        lines = execute(tmp, methods, [p["task"] for p in plans])
    rows = {}
    bounds = map(json.loads, (study / "domains/tasks.jsonl").read_bytes().splitlines())
    for p, line, condition in zip(plans, lines, bounds, strict=True):
        tag, values, a, da, s, ds = line.split("\t")
        check(tag == p["task"] and tag not in rows, tag)
        point = dict(zip(p["params"], json.loads(values), strict=True))
        check((condition["program"], condition["scenario"]) == (p["program"], p["scenario"]), tag)
        if tag in witnesses:
            check(point == witnesses[tag], tag)
        else:
            for name, (tp, lo, hi) in condition["typed_bounds"].items():
                value = point[name]
                if tp == "boolean":
                    check(type(value) is bool, tag)
                elif tp == "double" and math.isnan(value):
                    check(p["backend"] == "ieee_nan", tag)
                else:
                    check(lo <= value <= hi, (tag, name, value))
        point = {
            n: ("NaN" if isinstance(v, float) and math.isnan(v) else v) for n, v in point.items()
        }
        for target in (a, s):
            if target.startswith("b64:"):
                base64.b64decode(target[4:], validate=True).decode("utf-8")
        rows[tag] = dict(
            run_task=tag,
            program=p["program"],
            scenario=p["scenario"],
            scope="Java int" if tag in witnesses else "configured",
            input=json.dumps(point, separators=(",", ":"), allow_nan=False),
            T="true",
            original=a,
            D_original=da,
            slice=s,
            D_slice=ds,
            same_observation=str(a == s).lower(),
        )
    with output.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, next(iter(rows.values())), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows.values())
    print(
        len(rows),
        "Java inputs,",
        sum(r["same_observation"] == "false" for r in rows.values()),
        "output differences",
    )
    return rows

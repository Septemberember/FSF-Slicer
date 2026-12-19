import argparse
import csv
import gzip
import hashlib
import json
import re
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

import javalang
import z3

from fsf_tool.dataset import read_text_scenarios
from fsf_tool.executor import ConcolicExecutor
from fsf_tool.expression import ExpressionEngine, make_symbol
from fsf_tool.java_frontend import parse_java
from fsf_tool.models import FSFSpec, VariableSpec

LOW = -(2**31)
HIGH = 2**31 - 1


def check(ok, label):
    if not ok:
        raise ValueError(label)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def compact(data):
    return json.dumps(data, separators=(",", ":"), allow_nan=False)


def tokens(txt):
    return "".join(k.value for k in javalang.tokenizer.tokenize(txt + " "))


def signed(n):
    return n if n <= HIGH else n - 2**32


def point(model, symbols):
    return {k: signed(model.eval(v, model_completion=True).as_long()) for k, v in symbols.items()}


def equal(sx, x):
    check(x.keys() == sx.keys() and all(type(v) is int and LOW <= v <= HIGH for v in x.values()), x)
    return z3.And(*(v == x[k] for k, v in sx.items()))


def ball(sx, r):
    check(0 <= r <= 2**31, r)
    return z3.And(*(z3.And(v >= -r, v <= min(r, HIGH)) for v in sx.values()))


class Queries:
    def __init__(self, folder):
        self.folder = folder
        self.items = []
        folder.mkdir(parents=True)

    def query(self, name, *args):
        solver = z3.Solver()
        solver.set(timeout=60000, random_seed=0)
        solver.add(*args)
        result = solver.check()
        check(result != z3.unknown, (self.folder.name, name, solver.reason_unknown()))
        if name:
            path = self.folder / (name + ".smt2")
            check(not path.exists(), name)
            path.write_text(solver.to_smt2(), encoding="utf-8")
            self.items.append(
                dict(
                    file=str(path.relative_to(self.folder.parent.parent)),
                    status=str(result),
                    sha256=sha(path),
                )
            )
        return None if result == z3.unsat else solver.model()

    def exclude(self, name, *args):
        model = self.query(name, *args)
        check(model is None, (self.folder.name, name, model))


def integer_conjuncts(test):
    pending = [test]
    kept = []
    while pending:
        item = pending.pop()
        if z3.is_and(item):
            pending.extend(reversed(item.children()))
            continue
        terms = [item]
        seen = set()
        while terms:
            term = terms.pop()
            if z3.is_fp(term):
                break
            if term.get_id() not in seen:
                seen.add(term.get_id())
                terms.extend(term.children())
        else:
            kept.append(item)
    return z3.And(*kept)


def bisect_radius(q, test, sx, lo, hi):
    while lo + 1 < hi:
        middle = (lo + hi) // 2
        attempt = q.query(None, test, ball(sx, middle))
        if attempt is None:
            lo = middle
        else:
            hi = middle
    return hi


def minimum(q, t, sx, start):
    relaxed = integer_conjuncts(t)
    hi = bisect_radius(q, relaxed, sx, start, 2**31)
    if q.query(None, t, ball(sx, hi)) is None:
        check(q.query(None, t) is not None, "No input in the Java int domain")
        hi = bisect_radius(q, t, sx, hi, 2**31)
    ctx = z3.Context()
    solver = z3.Solver(ctx=ctx)
    solver.set(timeout=120000, random_seed=0)
    solver.add(z3.And(t, ball(sx, hi)).translate(ctx))
    check(solver.check() == z3.sat, "Cannot reproduce minimum input radius")
    return point(solver.model(), {name: v.translate(ctx) for name, v in sx.items()})


def first_point(condition, symbols):
    solver = z3.Optimize()
    solver.set(timeout=60000, priority="lex")
    solver.add(condition)
    for x in symbols.values():
        solver.minimize(x)
    check(solver.check() == z3.sat, "No canonical path witness")
    return point(solver.model(), symbols)


def paths(q, side, prog, t, sx, witness, defining):
    name = "return_value"
    ret = prog.return_type
    inputs = {k: VariableSpec(k, v, LOW, HIGH) for k, v in prog.parameters.items()}
    outputs = {name: VariableSpec(name, ret)}
    spec = FSFSpec(prog.method.name, inputs, outputs, [])
    machine = ConcolicExecutor(prog, spec, sx)
    solution = make_symbol(name, ret)
    types = {**prog.parameters, name: ret}
    theory = ExpressionEngine(types)
    permits = theory.evaluate_text(defining, {**sx, name: solution})
    points = []
    remaining = t
    test = witness
    for i in range(128):
        label = side + "_" + str(i)
        run = machine.execute(test)
        check(
            not run.exception and not run.truncated and name in run.outputs,
            (side, test, run.exception),
        )
        cond = run.path_condition
        check(q.query(label + "_path", remaining, cond, equal(sx, test)) is not None, label)
        value = run.outputs[name]
        if not z3.is_expr(value):
            value = z3.BitVecVal(value, 32) if ret == "int" else z3.FPVal(value, z3.Float64())
        legal = z3.And(permits, *theory.guards)
        good = z3.simplify(z3.substitute(legal, (solution, value)))
        q.exclude(label + "_sound", t, cond, z3.Not(good))
        q.exclude(label + "_unique", t, cond, legal, solution != value)
        points.append(test)
        remaining = z3.And(remaining, z3.Not(cond))
        next_model = q.query(label + "_remaining", remaining)
        if next_model is None:
            return "symbolic_partition", points
        test = first_point(remaining, sx)
    raise ValueError("Unfinished path partition")


def divergence(q, side, src, t, sx):
    shape = (
        r"publicclass\w+\{publicstaticint\w+\(int(\w+)(?:,int(\w+))?\)\{int(\w+)=([01]);"
        r"for\(int(\w+)=([01]);\5<=(\w+);\5\+\+\)\{\3=\3(\+1|\*\w+);\}return\3;\}\}"
    )
    m = re.fullmatch(shape, tokens(src))
    check(m is not None, "Unrecognized loop")
    x, n, acc, initial, idx, first, bound, operation = m.groups()
    check(bound in sx and operation in ("+1", "*" + x) and len({x, n, idx, acc}) == 4, side)
    i = z3.FreshConst(z3.BitVecSort(32))
    q.exclude(side + "_loop_entry", t, sx[bound] < int(first))
    q.exclude(side + "_loop_exit", t, z3.Or(i > sx[bound], i + 1 > sx[bound]))
    return "nontermination_invariant"


def interval(q, side, sc, sx, t, src):
    if len(sx) != 1:
        return None
    name = next(iter(sx))
    v = sx[name]
    pattern = rf"{re.escape(name)}>=(-?\d+)&&{re.escape(name)}<=(-?\d+)"
    found = re.fullmatch(pattern, tokens(sc.testing))
    d = tokens(sc.defining)
    if not re.fullmatch(r"Double\.compare\(return_value,[^,]+\)==0", d):
        return None
    if found:
        lo, hi = map(int, found.groups())
        if not 0 <= hi - lo < 4096:
            return None
        bounds = z3.And(v >= lo, v <= hi)
        q.exclude(side + "_interval", z3.Xor(t, bounds))
        return "exhaustive_interval", [{name: j} for j in range(lo, hi + 1)]
    guard = re.fullmatch(rf"{re.escape(name)}>(\d+)", tokens(sc.testing))
    if not guard or not re.fullmatch(r"Double\.compare\(return_value,[-0-9.]+\)==0", d):
        return None
    c = int(guard.group(1))
    code = tokens(src)
    start = (
        r"(?:importjava\.util\.\*;)?publicclass\w+\{publicstaticdouble\w+\(int"
        + re.escape(name)
        + r"\)\{(?:ArrayList<Integer>\w+=newArrayList<>\(\);|int\w+=-?\d+;)*"
    )
    simple = f"if({name}>{c}){{{name}={c};}}"
    signed_constant = z3.BitVecVal(c, 32)
    unconditional = f"{{{name}={c};}}"
    if re.match(start + re.escape(simple), code):
        state = z3.If(v > c, signed_constant, v)
    elif re.match(start + re.escape(unconditional), code):
        state = signed_constant
    else:
        return None
    q.exclude(side + "_clamp", t, state != c)
    return "constant_state_after_clamp", [{name: c + 1}, {name: HIGH}]


def verify_side(q, side, path, program, sc, t, sx, witness):
    code = path.read_text(encoding="utf-8")
    if sc.defining == "Diverges":
        return divergence(q, side, code, t, sx), [witness]
    if q.query(side + "_another", t, z3.Not(equal(sx, witness))) is None:
        check(
            sc.defining == "Exception"
            or re.fullmatch(
                r"return_value==(?:-?\d+|Integer\.(?:MIN|MAX)_VALUE)", tokens(sc.defining)
            ),
            sc.defining,
        )
        return "exhaustive_singleton", [witness]
    if sc.defining == "Exception":
        inputs = {k: VariableSpec(k, v, LOW, HIGH) for k, v in program.parameters.items()}
        spec = FSFSpec(program.method.name, inputs, {}, [])
        run = ConcolicExecutor(program, spec, sx).execute(witness)
        check(
            not run.truncated
            and run.exception
            and run.exception.startswith("java.lang.")
            and (sc.note is None or run.exception == sc.note),
            (side, run.exception, sc.note),
        )
        q.exclude(side + "_exception_coverage", t, z3.Not(run.path_condition))
        return "exception_path", [witness]
    narrow = interval(q, side, sc, sx, t, code)
    if narrow:
        return narrow
    return paths(q, side, program, t, sx, witness, sc.defining)


def make_probe(tag, prog, sc, targets, points):
    args = ",".join(prog.parameters)
    decl = ",".join("int " + k for k in prog.parameters)
    valid = f"static boolean T({decl}){{return {sc.testing};}}"
    invoke = ""
    if sc.defining != "Diverges":
        if sc.defining == "Exception":
            judge = f"err=={sc.note}.class" if sc.note else "err!=null"
        else:
            valid += (
                f"static boolean D({decl},{prog.return_type} return_value){{return {sc.defining};}}"
            )
            judge = f"err==null && D({args},({prog.return_type})value)"
        for target in targets:
            invoke += (
                "{ Object value=null; Class<?> err=null; try{value="
                + target
                + "."
                + prog.method.name
                + "("
                + args
                + ");}catch(Exception ex){err=ex.getClass();}"
            )
            invoke += (
                'line+="\\t"+(err==null?String.valueOf(value):"throw:"+err.getName())+"\\t"+('
                + judge
                + ");}"
            )
    by_value = [",".join(str(p[k]) for k in prog.parameters) for p in points]
    jobs = "".join(f"one({i},{v});" for i, v in enumerate(by_value))
    return f"""class {tag} {{
    {valid}
    static void one(int __id,{decl}){{
    if(!T({args}))throw new AssertionError("{tag}");
    String line="{tag}\\t"+__id;
    {invoke}
    DomainProbe.log.println(line);
    }}
    static void all(){{ {jobs} }}
    }}"""


def inspect(dataset, study, build, p, q, initial, folder):
    tag = p["task"]
    original = dataset / p["program"]
    sliced = study / "build" / build["relative_slice"]
    spec = original.with_suffix(".fsf.txt")
    check(
        sha(original) == build["original_sha256"] == p["java_sha256"]
        and sha(sliced) == build["slice_sha256"],
        tag,
    )
    check(sha(spec) == build["raw_fsf_sha256"] == p["raw_sha256"], tag)
    (sc,) = [s for s in read_text_scenarios(spec) if "T" + str(s.index) == p["scenario"]]
    check(sc.testing == build["testing"] and sc.defining == build["defining"], tag)
    check(set(p["params"].values()) == {"int"}, tag)
    sx = {k: make_symbol(k, "int") for k in p["params"]}
    engine = ExpressionEngine(p["params"])
    condition = engine.evaluate_text(sc.testing, sx)
    test = z3.And(condition, *engine.guards)
    radius = json.loads((study / "runs/protocol.json").read_bytes())["domain_radius"]
    witness = initial if initial is not None else minimum(q, test, sx, radius)
    r = max(map(abs, witness.values()))
    check(r > radius and q.query("admitted", test, equal(sx, witness)) is not None, (tag, witness))
    q.exclude("below_minimum", test, ball(sx, r - 1))
    row = dict(
        run_task=tag,
        program=p["program"],
        scenario=p["scenario"],
        method=p["method"],
        testing=sc.testing,
        defining=sc.defining,
        radius=radius,
        minimum_radius=r,
        witness=compact(witness),
        outcome_kind={"Exception": "exception", "Diverges": "divergence"}.get(sc.defining, "return"),
    )
    targets = []
    samples = {tuple(witness[k] for k in sx): witness}
    for side, path in (("original", original), ("slice", sliced)):
        evidence = json.loads(
            gzip.decompress((study / "runs" / tag / (side + ".json.gz")).read_bytes())
        )["evidence"]
        saved = z3.parse_smt2_string(evidence["empty_proof"])
        q.exclude(side + "_bounded", *saved)
        q.exclude(side + "_domain_check", z3.Xor(z3.And(*saved), z3.And(test, ball(sx, radius))))
        prog = parse_java(path, p["method"])
        check(prog.parameters == p["params"], tag)
        method, points = verify_side(q, side, path, prog, sc, test, sx, witness)
        row[side + "_method"] = method
        row[side + "_sha256"] = sha(path)
        for x in points:
            samples[tuple(x[k] for k in sx)] = x
        package = side + tag
        place = folder / package
        place.mkdir()
        cls = p["name"]
        (place / (cls + ".java")).write_bytes(
            ("package " + package + ";\n").encode() + path.read_bytes()
        )
        targets.append(package + "." + cls)
    check(row["original_method"] == row["slice_method"], tag)
    values = list(samples.values())
    return row, values, make_probe(tag, prog, sc, targets, values)


def compile_probes(tmp, methods, blocks):
    unit = "public class DomainProbe {static final java.io.PrintStream log=System.out; public static void main(String[] args){System.setOut(new java.io.PrintStream(java.io.OutputStream.nullOutputStream()));"
    unit += "".join(t + ".all();" for t in methods) + "}}\n" + "\n".join(blocks)
    (tmp / "DomainProbe.java").write_text(unit, encoding="utf-8")
    (tmp / "sources").write_text(
        "\n".join(sorted(str(f.relative_to(tmp)) for f in tmp.rglob("*.java")))
    )
    subprocess.run(
        [
            "javac",
            "-proc:none",
            "-J-XX:ActiveProcessorCount=2",
            "-encoding",
            "UTF-8",
            "-d",
            ".",
            "@sources",
        ],
        cwd=tmp,
        check=True,
        timeout=60,
    )
    text = subprocess.check_output(
        ["java", "-XX:ActiveProcessorCount=2", "-cp", ".", "DomainProbe"],
        cwd=tmp,
        text=True,
        timeout=180,
    )
    return text.splitlines()


def write_table(path, rows):
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, rows[0], lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--study", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--seeds", type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    plan = json.loads((args.study / "plan.json").read_bytes())
    built = [
        json.loads(line) for line in (args.study / "build/tasks.jsonl").read_bytes().splitlines()
    ]
    seeds = (
        {x["run_task"]: x["input"] for x in map(json.loads, args.seeds.read_bytes().splitlines())}
        if args.seeds
        else {}
    )
    facts, values, blocks, queries = {}, {}, [], []
    with tempfile.TemporaryDirectory() as temp:
        tmp = Path(temp)
        for p, b in zip(plan, built, strict=True):
            if p["backend"] != "empty":
                continue
            tag = p["task"]
            check(tag not in facts and re.fullmatch("Task[0-9]+", tag), tag)
            q = Queries(args.out / "queries" / tag)
            row, points, code = inspect(args.dataset, args.study, b, p, q, seeds.get(tag), tmp)
            facts[tag] = row
            values[tag] = points
            blocks.append(code)
            queries.extend(q.items)
            print(tag, row["original_method"], len(points), flush=True)
        if not blocks:
            print("No empty domains")
            return
        lines = compile_probes(tmp, facts, blocks)
    seen = set()
    observations = []
    for line in lines:
        tag, i, *pairs = line.split("\t")
        key = tag, int(i)
        check(key not in seen and 0 <= int(i) < len(values[tag]), key)
        seen.add(key)
        divergence = facts[tag]["outcome_kind"] == "divergence"
        if divergence:
            check(not pairs, tag)
        else:
            a, d_a, b, d_b = pairs
            check(a == b and d_a == d_b == "true", (tag, i, pairs))
        observations.append(
            dict(
                run_task=tag,
                input=compact(values[tag][int(i)]),
                T="true",
                original=pairs[0] if pairs else "",
                D_original=pairs[1] if pairs else "",
                slice=pairs[2] if pairs else "",
                D_slice=pairs[3] if pairs else "",
            )
        )
    for tag, row in facts.items():
        check(all((tag, i) in seen for i in range(len(values[tag]))), tag)
        row["jvm_T_checks"] = len(values[tag])
        row["outcome_pairs"] = len(values[tag]) if row["outcome_kind"] != "divergence" else 0
        row["status"] = {
            "return": "functional_relation_verified",
            "exception": "exception_event_verified",
            "divergence": "divergence_verified",
        }[row["outcome_kind"]]
    write_table(args.out / "checks.csv", list(facts.values()))
    write_table(args.out / "observations.csv", observations)
    write_table(args.out / "queries.csv", queries)
    (args.out / "witnesses.jsonl").write_text(
        "".join(compact(dict(run_task=k, input=v[0])) + "\n" for k, v in values.items())
    )
    print(
        len(queries),
        "queries",
        len(observations),
        "Java checks",
        dict(Counter(r["status"] for r in facts.values())),
    )


if __name__ == "__main__":
    main()

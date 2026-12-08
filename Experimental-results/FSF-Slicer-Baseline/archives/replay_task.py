"""Recompile both Java sources and replay the archived task inputs on a JVM."""
import argparse
import base64
import json
import subprocess
import tempfile
import zipfile
from pathlib import Path

ROOT=Path(__file__).resolve().parent

def checked(args):
    return subprocess.run(args,check=True,timeout=120,capture_output=True,text=True).stdout

def encode(value, kind):
    if kind=="char" and isinstance(value,str):return str(ord(value))
    if kind=="boolean":return str(value).lower()
    return str(value)

def main(task, method, archive):
    with zipfile.ZipFile(archive) as z, tempfile.TemporaryDirectory() as temp:
        tmp=Path(temp)
        rd=lambda p:json.loads(z.read(p))
        row=next(r for r in rd("method-results.json") if (r["task_id"],r["method"])==(task,method))
        case=next(t for t in rd("tasks.json") if t["task_id"]==task)
        program=next(t for t in rd("programs.json") if t["program_id"]==case["program_id"])
        inputs=tmp/"inputs.tsv"
        params=[d["type"] for d in case["parameters"]]
        inputs.write_text("".join("\t".join(encode(v,k) for v,k in zip(x,params))+"\n" for x in case["all_values"]))
        checked(["javac","-proc:none","-d",str(tmp),str(ROOT/"ObserveBatch.java")])
        for key, source, observations in [("original",program["canonical_file"],row["original_events"]),
                                          ("slice",row["reconstructed"],row["slice_events"])]:
            folder=tmp/key;folder.mkdir()
            java=folder/Path(source).name;java.write_bytes(z.read(source))
            checked(["javac","-proc:none","-encoding","UTF-8","-d",str(folder),str(java)])
            command=["java","-cp",str(tmp),"ObserveBatch",str(folder),program["class_name"],
                     program["method"],",".join(params),str(inputs)]
            events=[]
            for line in checked(command).splitlines():
                fields=line.split("\t")
                if len(fields)>=7 and fields[:2]==["FSF_OBSERVER_V1","RESULT"]:
                    events.append([int(fields[2]),fields[3]]+[base64.b64decode(x).decode() for x in fields[4:6]])
            expected=[[ev[k] for k in ["index","kind","type","value"]] for ev in rd(observations)]
            assert events==expected,(task,method,key,len(events),len(expected))
            print(task,method,key,len(events),"observations match")

if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task")
    parser.add_argument("method", choices=("FSF", "Slicer4J", "JavaSlicer"))
    parser.add_argument("--archive", type=Path, required=True, help="Path to a native records archive")
    args = parser.parse_args()
    main(args.task, args.method, args.archive)

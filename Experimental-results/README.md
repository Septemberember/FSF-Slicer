# Experimental results

The [program manifest](program_manifest.csv) lists 250 Java programs. The [task manifest](task_manifest.csv) pairs each program with its functional scenarios, giving 740 tasks. Use `program_id` to join the manifests and `task_id` to match rows across workbooks.

| Paper | Workbook | Contents |
| --- | --- | --- |
| Table 2 | [Program size](rq1.xlsx) | Lines of code, executable statements and cyclomatic complexity for the original programs and slices from FSF-Slicer, Slicer4J and JavaSlicer |
| Table 3 | [Verification time](rq2.xlsx) | Ten paired measurements per task in milliseconds, indexed by `task_id` and `repeat`. Slice totals include construction. |
| Table 4 | [Verification results](rq3.xlsx) | Soundness and completeness judgments matched conclusively for 718 tasks. Both analyses were inconclusive for the remaining 22. |

## Supporting checks

The [Slicer4J](FSF-Slicer-Baseline/) and [JavaSlicer](FSF-Slicer-JavaSlicer/) records cover 570 shared replay tasks. A separate [JVM replay](Independent-JVM-Verification/) compares 159 scenarios. These checks use their own inputs and task IDs and do not reproduce all 740 workbook rows.

From the repository root, run `python Experimental-results/verify_baselines.py` to check the archived baseline records. The [full snapshot](https://github.com/Septemberember/FSF-Slicer/tree/940cdb330970c15bd26c66561e8107808438f28a/Experimental-results) includes earlier runs, diagnostics and third-party source copies. [Download the snapshot](https://github.com/Septemberember/FSF-Slicer/archive/940cdb330970c15bd26c66561e8107808438f28a.zip).

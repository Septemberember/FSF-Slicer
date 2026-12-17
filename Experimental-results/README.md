# Experimental results

[run_config.json](run_config.json) records the experimental environment, input and output bounds policy, solver settings and analysis limits.

The [program manifest](program_manifest.csv) lists 250 Java programs. The [task manifest](task_manifest.csv) pairs each program with its functional scenarios, giving 740 tasks. Use `program_id` to join the manifests and `task_id` to match rows across workbooks.

| Paper | Workbook | Contents |
| --- | --- | --- |
| Table 2 | [Program size](rq1.xlsx) | Lines of code, executable statements and cyclomatic complexity for the original programs and slices from FSF-Slicer, Slicer4J and JavaSlicer |
| Table 3 | [Verification time](rq2.xlsx) | Ten paired measurements per task in milliseconds, indexed by `task_id` and `repeat`. Slice totals include construction. |
| Table 4 | [Verification results](rq3.xlsx) | Soundness and completeness judgments matched conclusively for 718 tasks. Both analyses were inconclusive for the remaining 22. |

## Task records

The [task mapping](experiment_task_mapping.xlsx) links each scenario to its line in [verdicts.jsonl](verdicts.jsonl) through `result_record`. Each line gives the original and slice judgments for one `task_id`. The [diagnostics workbook](diagnostics_22.xlsx) lists the 22 inconclusive tasks.

[timing_raw.jsonl](timing_raw.jsonl) contains 7,400 paired records. Match each record to Table 3 by `task_id` and `repeat`. For each side, subtract `start_ms` from `end_ms` to get the total in milliseconds. The file does not report slice construction time separately.

The [review records](witnesses/review.jsonl) cover 425 tasks. For each of these tasks, `review_line` in `verdicts.jsonl` gives the corresponding line number, starting at 1. The `retired_only` field preserves earlier encodings for 186 tasks labeled unsound and 295 labeled incomplete, with 86 tasks in both groups. These encodings cannot be used directly as Java test inputs.

## Supporting checks

The [Slicer4J](FSF-Slicer-Baseline/) and [JavaSlicer](FSF-Slicer-JavaSlicer/) records cover 570 shared replay tasks. A separate [JVM replay](Independent-JVM-Verification/) compares 159 scenarios.

From the repository root, run `verify_baselines.py` to check the archived baseline records.

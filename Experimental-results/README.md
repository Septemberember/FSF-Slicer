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

[timing_raw.jsonl](timing_raw.jsonl) contains 7,400 paired records. Match each record to Table 3 by `task_id` and `repeat`. Use `original_total_ms` and `slice_total_ms` for the paired totals.

From the repository root, run `python Experimental-results/verify_records.py` to check the records and [file checksums](../SHA256SUMS).

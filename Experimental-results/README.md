# Experimental results

This directory contains the summaries in Tables 2–4 of the paper, along with two manifests indexing the workbook records.

The RQ1 workbook corresponds to Table 2 on program scale. It gives original and slice counts for lines of code, executable statements, and cyclomatic complexity, with slice-to-original ratios for FSF-Slicer, Slicer4J, and JavaSlicer. [rq1.xlsx](rq1.xlsx)

The RQ2 workbook contains ten paired timing records per task in milliseconds. Table 3 includes slice construction in the sliced-route total. Subtracting dynamic execution, path derivation, and SMT solving from `slice_total_ms` gives `slice_unitemized_ms`, which combines construction and other overhead. [rq2.xlsx](rq2.xlsx)

The RQ3 workbook corresponds to Table 4 on preservation of verification results. It pairs the soundness and completeness judgments for the original program and its slice. Of the 740 tasks, 718 have definite judgments in both cases and 22 are inconclusive. [rq3.xlsx](rq3.xlsx)

The program manifest lists 250 program IDs, their categories, and scenario counts. The task manifest lists 740 tasks, one per program and scenario pair. [Program manifest](program_manifest.csv) · [Task manifest](task_manifest.csv)

Use `task_id` to match records across workbooks and `program_id` to link the two manifests. The combination of `task_id` and `repeat` identifies a single row in RQ2.

## Separate execution records

- [FSF-Slicer 2.2.0.dev5](Current-tool/) includes 740 build records and ten paired runs for each of 642 scenarios. The [verification command](../REPRODUCIBILITY.md#check-the-saved-records) reads `records.zip` directly.
- [JVM replay](Independent-JVM-Verification/) covers 159 scenarios using archived 2.0.1 slices.
- [Baseline checks](verify_baselines.py) cover 570 archived tasks with FSF, [Slicer4J](FSF-Slicer-Baseline/) and [JavaSlicer](FSF-Slicer-JavaSlicer/).
- [Dev3 diagnostics](FSF-Slicer-Dev3-Diagnostic-Cases/) document 22 validation and support cases before verification.

These records have their own task identifiers and input domains. They do not establish a task-by-task link to the workbook rows or independently verify the reported totals for 740 tasks.

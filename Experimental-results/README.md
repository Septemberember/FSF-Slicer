# Experimental results

This directory contains the summaries in Tables 2–4 of the paper, along with two manifests indexing the workbook records.

The RQ1 workbook corresponds to Table 2 on program scale. It gives original and slice counts for lines of code, executable statements, and cyclomatic complexity, with slice-to-original ratios for FSF-Slicer, Slicer4J, and JavaSlicer. [rq1.xlsx](rq1.xlsx)

The RQ2 workbook contains ten paired timing records per task in milliseconds. Table 3 includes slice construction in the sliced-route total. Subtracting dynamic execution, path derivation, and SMT solving from `slice_total_ms` gives `slice_unitemized_ms`, which combines construction and other overhead. [rq2.xlsx](rq2.xlsx)

The RQ3 workbook corresponds to Table 4 on preservation of verification results. It pairs the soundness and completeness judgments for the original program and its slice. Of the 740 tasks, 718 have definite judgments in both cases and 22 are inconclusive. [rq3.xlsx](rq3.xlsx)

The program manifest lists 250 program IDs, their categories, and scenario counts. The task manifest lists 740 tasks, one per program and scenario pair. [Program manifest](program_manifest.csv) · [Task manifest](task_manifest.csv)

Use `task_id` to match records across workbooks and `program_id` to link the two manifests. The combination of `task_id` and `repeat` identifies a single row in RQ2.

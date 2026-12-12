# JavaSlicer baseline

JavaSlicer 1.3.1 computes static backward slices from the return statements of the target method. The [static rerun](validation/static-rerun/task-results.jsonl) lists 941 tasks. It reproduced 938 slices byte for byte and compiled all 938. Three tasks lacked a slice in both runs.

The [historical JVM summary](validation/jvm-replay/summary.json) reports 740 tasks. The retained [three-method replay records](../FSF-Slicer-Baseline/validation/cohort-replay/paired_checks.jsonl) support task-level checks for 570. Run [verify_baselines.py](../verify_baselines.py) with Python 3.12 to verify the archived files and recorded JVM observations.

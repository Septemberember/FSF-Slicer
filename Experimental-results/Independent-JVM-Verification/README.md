# Independent JVM replay

This replay compares 62 Java programs with their archived FSF-Slicer slices across 159 scenarios. For each scenario, it tests every integer in [-100, 100] that satisfies the input condition. All 12,462 pairs produced the same return value or exception type. See the [summary](summary.json).

Both soundness and completeness matched the archived TBFV judgments in [148 scenarios](scenario_results.csv). Of the [remaining 11](additional_scenarios.json), five had partial or inconclusive comparisons and six had no recorded verdict. The replay uses the archived TBFV results, including the `fresh_tbfv_*` fields.

Run the [replay package](jvm_replay.zip) from the repository root with Python 3.12, JDK 26 and new output directories.

```sh
python -m zipfile -e Experimental-results/Independent-JVM-Verification/jvm_replay.zip jvm-replay
python jvm-replay/replay.py --repo . --out jvm-run
```

The script checks source hashes, compares the first 11 fields of each scenario record by `task_id` and verifies the summary.

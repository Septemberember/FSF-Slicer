# Independent JVM replay

This replay compares 62 Java programs with their archived FSF-Slicer slices across 159 scenarios. For each scenario, it tests every integer in [-100, 100] that satisfies the input condition. All 12,462 pairs produced the same return value or exception type. See the [summary](summary.json).

Both soundness and completeness matched the archived TBFV judgments in 148 scenarios. The [scenario results](scenario_results.csv) record matches for all 159 scenarios in the `fresh_tbfv_*` fields.

Use the Python and OpenJDK versions in [run_config.json](../run_config.json). Run the [replay package](jvm_replay.zip) from the repository root with new output directories.

```sh
python -m zipfile -e Experimental-results/Independent-JVM-Verification/jvm_replay.zip jvm-replay
python jvm-replay/replay.py --repo . --out jvm-run
```

The script checks source hashes, compares all fields of each scenario record and verifies the summary.

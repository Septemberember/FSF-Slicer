# Bounded JVM replay

[Summary](summary.json) · [148 definite comparisons](scenario_results.csv) · [11 other scenarios](additional_scenarios.json) · [Replay package](jvm_replay.zip)

The replay compares 62 original programs with their archived FSF-Slicer 2.0.1 slices for 159 single-integer scenarios. It enumerates the inputs satisfying T in [−100, 100], compares the two JVM outcomes and evaluates each route against D. All 12,462 input pairs had equal outcomes within this domain.

For 148 scenarios, both soundness and completeness agreed with the definite archived TBFV judgments. The other 11 had five partial or inconclusive comparisons and six without a verdict. The `fresh_tbfv_*` columns refer to an earlier TBFV run. The commands below rerun only the JVM check and use the archived slices and TBFV records as inputs.

From the repository root, use new output directories with Python 3.12 and JDK 26 on the path.

```sh
python -m zipfile -e Experimental-results/Independent-JVM-Verification/jvm_replay.zip jvm-replay
python jvm-replay/replay.py --repo . --out jvm-run
```

The script verifies SHA-256 hashes of the Java files, specifications and slices. It writes per-input observations and per-scenario comparisons to `jvm-run/`, checks the first 11 fields of each published record by `task_id` and checks the summary. Missing, duplicate or mismatched records cause the check to fail.

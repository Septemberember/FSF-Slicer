# Slicer4J baseline

Slicer4J uses [training inputs](slicer4j-inputs/frozen-inputs.jsonl) that satisfy each scenario condition to compute dynamic backward slices. The adapter reconstructs [executable Java slices](reconstructed-slices/) from the selected lines. All 570 [reconstruction checks](validation/v3-reconstruction/task_checks.jsonl) matched the archived source byte for byte.

The [JVM replay](validation/cohort-replay/paired_checks.jsonl) compares the original program with FSF-Slicer, Slicer4J and JavaSlicer slices on training and held-out inputs. It covers 570 tasks across 250 programs in 56 families. Table 2 uses 740 tasks.

From the repository root, run `python Experimental-results/FSF-Slicer-Baseline/archives/verify_native.py` to check the [native evidence](archives/native-evidence-completion.zip). See [source revisions](upstream/UPSTREAM-SOURCES.md) and [baseline checks](../README.md#supporting-checks).

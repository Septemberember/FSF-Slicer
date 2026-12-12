# Slicer4J baseline

Slicer4J computes dynamic backward slices from training executions that satisfy the scenario predicate. The Java adapter reconstructs executable source from the selected lines.

The [reconstruction records](validation/v3-reconstruction/task_checks.jsonl) contain 570 byte matches. For the same 570 tasks, the [JVM replay](validation/cohort-replay/paired_checks.jsonl) compares FSF, Slicer4J and JavaSlicer with their original programs on training and held-out inputs. These tasks span 250 programs in 56 families.

The 740-task averages in Table 2 have a different denominator. Run [verify_baselines.py](../verify_baselines.py) with Python 3.12 to verify the archived files and recorded JVM observations.

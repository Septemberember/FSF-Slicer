# Slicer4J baseline

[Slicer4J.zip](Slicer4J.zip) contains the current 740 slices. The files in `reconstructed-slices/` are from an earlier dataset.

Slicer4J uses [training inputs](slicer4j-inputs/frozen-inputs.jsonl) that satisfy each scenario condition to compute dynamic backward slices. The adapter reconstructs [executable Java slices](Slicer4J.zip) from the selected lines.
The [JVM replay](observations.csv.gz) compares the original program with FSF-Slicer, Slicer4J and JavaSlicer slices on training and held-out inputs.

From the repository root, run `python Experimental-results/verify_baselines.py --by-category` to check the [baseline records](current_inputs.csv). See [native evidence](native_evidence.zip) and [source revisions](runtime/sources.json).

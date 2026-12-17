# JavaSlicer baseline

JavaSlicer computes static backward slices from the return statements of each target method.

The [JavaSlicer replay summary](validation/jvm-replay/summary.json) covers 740 tasks. The [three-method comparison](../FSF-Slicer-Baseline/validation/cohort-replay/paired_checks.jsonl) covers 570 shared tasks.

To regenerate the slices, run `python Experimental-results/FSF-Slicer-JavaSlicer/scripts/rerun_static.py --output static-run` from the repository root with a new output directory. See the [slicing criterion](criteria-and-inputs/criterion.json), [validation inputs](criteria-and-inputs/frozen-validation-inputs.jsonl) and [source revisions](upstream/UPSTREAM-SOURCES.md).

# Reproducibility

Use Python 3.12 and JDK 26. From `Tool/`, run `python -m pip install javalang PyYAML z3-solver`, then `python -m fsf_tool corpus --dataset ../FSF-Slicer-Dataset --output ../run` to test all 740 scenarios.

<a id="check-the-saved-records"></a>Verify the new run with `python -m fsf_tool check-run --output ../run`. For the [archived results](Experimental-results/), follow the [original verification instructions](https://github.com/Septemberember/FSF-Slicer/blob/4c97e8fbda362378452173957e2728b33ced2718/REPRODUCIBILITY.md#check-the-saved-records).

# Reproducibility

Use Python 3.12 and JDK 26. From `Tool/`, run `python -m pip install javalang PyYAML z3-solver`, then `python -m fsf_tool corpus --dataset ../FSF-Slicer-Dataset --output ../run` to test all 740 scenarios.

<a id="check-the-saved-records"></a>Verify the new run with `python -m fsf_tool check-run --output ../run`. 

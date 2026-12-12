# FSF-Slicer 2.2.0.dev5 measurements

[Summary by category](summary.json) · [Records and run scripts](records.zip) · [Tool and dataset revision](https://github.com/Septemberember/FSF-Slicer/tree/8639d4c3d37a7255f1ecdd6c8fe42cf01d1d9520)

This run uses the Java files and specifications at the linked revision, independently of the workbook IDs. Each scenario is identified by its dataset path and T number. The inventory covers all 250 programs and 740 scenarios. The build produced 642 compiled slices. It marked 25 scenarios as empty during validation and 73 as unavailable. Each program's `build.json` gives the status and diagnostic for every scenario. The build drops empty conditions only when they are the only validation errors and revalidates the remaining family.

## Results

The run timed 642 scenarios from 231 programs in ten paired repetitions each. The size columns give the percentage retained. The time ratio includes full slice construction. The last two columns count scenarios with definite and identical soundness and completeness judgments in the first pair and across all ten pairs, respectively.

| Category | All | Timed | LOC | Statements | Complexity | Time ratio | First match | Stable match |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Branched | 339 | 303 | 43.50% | 33.23% | 31.86% | 0.6963 | 300 | 293 |
| Sequential | 137 | 127 | 98.82% | 96.46% | 100.00% | 0.9227 | 127 | 127 |
| Single-path-Loop | 57 | 27 | 63.20% | 52.60% | 56.48% | 0.9689 | 23 | 23 |
| Multi-path-Loop | 104 | 89 | 55.56% | 48.76% | 49.31% | 0.9384 | 86 | 86 |
| Nested-Loop | 103 | 96 | 57.79% | 50.96% | 39.78% | 0.8708 | 84 | 84 |
| Overall | 740 | 642 | 59.08% | 51.36% | 49.98% | 0.8122 | 620 | 613 |

The mean task-level time ratio was 0.8122 (95% interval 0.7525–0.8698). Slicing was faster for 435 of the 642 scenarios. The mean absolute saving was 9.00 ms (95% interval −5.42 to 22.81 ms). The interval for the absolute saving includes zero.

Among the 642 paired scenarios, 613 had stable, matching definite judgments. On 16 scenarios both routes remained inconclusive and on 13 at least one judgment varied across repetitions. The 613 stable matches cover 82.84% of the full 740-scenario inventory.

## Check the saved run

From the repository root, use Python 3.12 with the [tool dependencies](../../README.md#installation) installed. The check reads the ZIP in place, verifies the source and specification hashes, recounts the original programs and slices, checks paired runs against the first verification reports and recomputes the summary.

```sh
python Experimental-results/Current-tool/verify.py
```

## Run again

Use JDK 26 and a new output directory. The commands below use six build workers and eight measurement workers. Each task runs the two routes sequentially and alternates their order. Elapsed times and solver outcomes can vary with machine load.

```sh
export PYTHONHASHSEED=0
python -m zipfile -e Experimental-results/Current-tool/records.zip saved
python saved/prepare_corpus.py --dataset FSF-Slicer-Dataset --output fresh/inputs --bound 500 --solver-budget-ms 10000
python saved/run_corpus.py build --inventory fresh/inputs/inventory.json --output fresh/primary --workers 6 --task-seconds 180 --project-empty
python saved/run_corpus.py measure --inventory fresh/inputs/inventory.json --output fresh/primary --workers 8 --task-seconds 480 --repeats 10
python Experimental-results/Current-tool/verify.py --run fresh > fresh/summary.json
```

## Read the results

- **Size.** For each compiled task, divide each slice count by the corresponding original count. Average the ratios with equal task weights. The counts cover Java token lines, executable statements and cyclomatic complexity.
- **Time.** Each `runs.jsonl` stores paired times in milliseconds. Both routes include parsing, verification and result serialization. Slice time also includes graph and source construction. Compilation is checked separately. Divide the mean slice time by the mean original time for each task, then average the ratios. A zero original phase mean excludes that task from the phase ratio. The 95% interval resamples programs with replacement 2,000 times using seed 0.
- **Judgments.** `first_pair` uses the first measurement. `all_repetitions` counts a pair as definite only if both judgments on both routes stay definite and unchanged across all repetitions. The two judgment summaries use the measured scenarios as denominators. Fields ending in `_over_inventory` use all scenarios in the group. Unavailable scenarios remain in the build counts. No additional JVM verdicts enter these totals.

The recorded environment was macOS 26.3.2 on ARM64, Python 3.12.16, Z3 4.12.2 and JDK 26. The input interval is [−500, 500] within the declared numeric type. Boolean and character inputs retain their native domains. The tool stops starting new primary solver checks after 10,000 ms of cumulative solver time per route. Individual queries also have a 10,000 ms timeout. The effective specifications and run protocols are in `inputs/` and `primary/` inside the ZIP.

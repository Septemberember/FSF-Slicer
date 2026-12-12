# Reproducing FSF-Slicer runs

## Installation

Run the commands from the repository root with Python 3.12 and JDK 26. Make sure `java` and `javac` are on your path. Create a virtual environment on macOS or Linux with the following commands.

```sh
python3 -m venv .venv
. .venv/bin/activate
```

On Windows, use PowerShell.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

Install the [tool](Tool/) in the active environment and check its dependencies.

```sh
python -m pip install ./Tool
fsf-tbfv doctor
```

## Run a dataset example

The [absolute value example](FSF-Slicer-Dataset/Branched3/Abs_Original/) splits the default integer range [−100, 100] into negative and nonnegative inputs.

```sh
fsf-tbfv analyze --java FSF-Slicer-Dataset/Branched3/Abs_Original/Abs_Original.java --fsf FSF-Slicer-Dataset/Branched3/Abs_Original/Abs_Original.fsf.txt --output demo-output
```

Open `demo-output/report.html` to compare the methods. The directory also contains `report.json` and the generated Java files in `slices/`.

## Check the saved records

```sh
python Experimental-results/Current-tool/verify.py
python Experimental-results/verify_baselines.py
```

The first check verifies the [version 2.2.0.dev5 archive](Experimental-results/Current-tool/records.zip) against the tool, specifications and Java files. It recounts the slices and recomputes the summary. Add `--json` to print the full results by category. The second check validates the archived baseline records. The [JVM replay](Experimental-results/Independent-JVM-Verification/) has its own instructions for version 2.0.1.

## Repeat the current experiment

Use new output directories. Set `PYTHONHASHSEED` to `0` before starting Python. In PowerShell, use `$env:PYTHONHASHSEED = "0"` in place of the first line.

```sh
export PYTHONHASHSEED=0
python -m zipfile -e Experimental-results/Current-tool/records.zip saved
python saved/prepare_corpus.py --dataset FSF-Slicer-Dataset --output fresh/inputs --bound 500 --solver-budget-ms 10000
python saved/run_corpus.py build --inventory fresh/inputs/inventory.json --output fresh/primary --workers 6 --task-seconds 180 --project-empty
python saved/run_corpus.py measure --inventory fresh/inputs/inventory.json --output fresh/primary --workers 8 --task-seconds 480 --repeats 10
python Experimental-results/Current-tool/verify.py --run fresh > fresh/summary.json
```

The recorded run used macOS on ARM64, Python 3.12.16, JDK 26 and Z3 4.12.2. Numeric inputs were bounded to [−500, 500] within their declared types. Booleans and characters kept their native domains. Each verification route had a 10,000 ms solver budget. Timings and solver outcomes can vary by host.

Each `build.json` records the status of every scenario in that program. When empty input domains are the only validation errors, the build excludes those scenarios and revalidates the rest. Of 740 scenarios, 642 compiled and completed ten paired runs, 25 were marked empty and 73 were unavailable.

Each `runs.jsonl` pairs the original and slice by dataset path, scenario and repetition. The routes alternate order. The time ratio divides the mean slice time, including construction, by the mean original time for each scenario. The summary averages these ratios and estimates 95% intervals by resampling programs 2,000 times with seed 0.

A stable match requires definite, identical soundness and completeness judgments across both routes and all repetitions. The [historical protocol](https://github.com/Septemberember/FSF-Slicer/blob/52cf10e63322a462244d917f385c950dced5bf99/REPRODUCIBILITY.md) describes the setup reported in the paper.

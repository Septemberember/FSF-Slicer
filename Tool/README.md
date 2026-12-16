# FSF-Slicer 2.2.0.dev7

Use Python 3.12 and JDK 26 with `java` and `javac` on your path. In a virtual environment, run these commands from the repository root.

```sh
python -m pip install ./Tool
fsf-tbfv doctor
fsf-tbfv corpus --dataset FSF-Slicer-Dataset --output run --workers 8 --repeats 10
fsf-tbfv check-run --output run
```

Use a fresh output directory and trusted inputs. The corpus command compiles and runs Java code. See `run/report/tasks.csv` for scenario results and `run/report/summary.json` for totals. Use `fsf-tbfv --help` for single-program commands.

The archived Dev5 results require the original source hashes. Run the [archive checks](https://github.com/Septemberember/FSF-Slicer/blob/4c97e8fbda362378452173957e2728b33ced2718/REPRODUCIBILITY.md#check-the-saved-records) in a checkout of commit `4c97e8f`.

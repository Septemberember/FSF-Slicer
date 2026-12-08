# FSF-Slicer

FSF-Slicer builds executable Java slices for Functional Scenario Form (FSF) specifications and checks functional soundness and completeness using symbolic execution and Z3.

An FSF scenario supplies a testing condition `T` for the input domain and a defining condition `D` for the required outputs. The tool checks the original method and its slice under the same scenario.

Use Python 3.10 or later and JDK 17 or later. From `Tool/`, run `./install.sh` on Linux or macOS.

Run the bundled calculator example from `Tool/`.

```sh
.venv/bin/fsf-tbfv analyze \
  --java examples/Calculator.java \
  --fsf examples/calculator_full.fsf.yaml \
  --output calculator-output
```

The output directory contains the generated Java slices, JSON and HTML reports, and the program dependence graph.

Use `fsf-tbfv --help` for the commands and the reproduction guide for the paper's examples. The tool is distributed under the MIT license. [Reproduction guide](../REPRODUCIBILITY.md) · [License](LICENSE)

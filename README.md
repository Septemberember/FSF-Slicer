# FSF-Slicer

FSF-Slicer is the artifact repository for the manuscript **“FSF-Guided Program Slicing for Testing-Based Formal Verification of Functional Soundness and Completeness.”**

The artifact contains a Java dataset, task-level experimental results, category-level summaries, and an executable prototype tool for **FSF-guided program slicing** and **testing-based formal verification (TBFV)**. Given a Java program and a Functional Scenario Form (FSF) specification, the tool constructs executable scenario-specific slices for functional scenarios \((T_i,D_i)\), and then compares the original program and the generated slices with respect to program scale, verification cost, and verification-result preservation.

## Main Idea

For each functional scenario \((T_i,D_i)\):

- \(T_i\) defines the input domain and is used to identify scenario-relevant inputs and prune infeasible branches.
- \(D_i\) defines the output behavior that should be preserved.
- FSF-Slicer constructs an executable Java slice that preserves the verification-relevant behavior of the original program under the selected functional scenario.
- TBFV is then applied to analyze functional soundness and functional completeness on the original program and on the corresponding slice under the same settings.

## Repository Layout

```text
.
├── README.md
├── REPRODUCIBILITY.md
├── Experimental-results/
│   ├── program_manifest.csv
│   ├── task_manifest.csv
│   ├── rq1.xlsx
│   ├── rq2.xlsx
│   └── rq3.xlsx
├── FSF-Slicer-Dataset/
│   ├── Branched3/
│   ├── Sequential3/
│   ├── Single-path-Loop3/
│   ├── Multi-path-Loop3/
│   └── Nested-Loop3/
└── Tool/
    ├── fsf_tool/
    ├── pyproject.toml
    ├── LICENSE
    └── licenses/
```

## Artifact Contents

### 1. Java Dataset

The Java programs used in the experiment are placed under `FSF-Slicer-Dataset/`. The dataset is organized into five structural categories:

| Category | Directory |
|---|---|
| Branched programs | `FSF-Slicer-Dataset/Branched3/` |
| Sequential programs | `FSF-Slicer-Dataset/Sequential3/` |
| Single-path-loop programs | `FSF-Slicer-Dataset/Single-path-Loop3/` |
| Multi-path-loop programs | `FSF-Slicer-Dataset/Multi-path-Loop3/` |
| Nested-loop programs | `FSF-Slicer-Dataset/Nested-Loop3/` |

### 2. Experimental Results

The `Experimental-results/` directory contains the result workbooks for the three research questions and the experiment manifests.

| File | Description |
|---|---|
| `program_manifest.csv` | Program-level manifest, including program identifiers, categories, and scenario counts. |
| `task_manifest.csv` | Scenario-specific task manifest. Each task corresponds to one \((P,(T_i,D_i))\) pair. |
| [rq1.xlsx](Experimental-results/rq1.xlsx) | RQ1 results for program-scale reduction. |
| [rq2.xlsx](Experimental-results/rq2.xlsx) | RQ2 results for verification cost. |
| [rq3.xlsx](Experimental-results/rq3.xlsx) | RQ3 results for verification-result preservation. |

The experiment contains **250 Java programs** and **740 scenario-specific verification tasks**.

| Category | Programs | Tasks | Average FSFs |
|---|---:|---:|---:|
| Branched | 100 | 339 | 3.39 |
| Sequential | 63 | 137 | 2.17 |
| Single-path-Loop | 21 | 57 | 2.71 |
| Multi-path-Loop | 31 | 104 | 3.35 |
| Nested-Loop | 35 | 103 | 2.94 |
| Overall | 250 | 740 | 2.96 |

### RQ1: Program-Scale Reduction

RQ1 evaluates whether FSF-guided slicing reduces the static scale of programs.

| Category | LOC Ratio | Executable Statement Ratio | Cyclomatic Complexity Ratio |
|---|---:|---:|---:|
| Branched | 0.4690 | 0.3546 | 0.3478 |
| Sequential | 0.9930 | 1.0000 | 1.0000 |
| Single-path-Loop | 0.7340 | 0.5998 | 0.7000 |
| Multi-path-Loop | 0.5780 | 0.5000 | 0.5553 |
| Nested-Loop | 0.5130 | 0.4875 | 0.4702 |
| Overall | 0.6079 | 0.5319 | 0.5419 |

The ratios are computed as `slice/original`. Lower values indicate stronger reduction.

### RQ2: Verification-Cost Reduction

RQ2 evaluates whether FSF-guided slicing reduces the cost of TBFV.

| Category | Dynamic Execution Ratio | Path Derivation Ratio | SMT Solving Ratio | Total Time Ratio |
|---|---:|---:|---:|---:|
| Branched | 0.653 | 0.721 | 0.660 | 0.682 |
| Sequential | 0.943 | 0.982 | 0.964 | 0.971 |
| Single-path-Loop | 0.893 | 0.849 | 0.863 | 0.874 |
| Multi-path-Loop | 0.742 | 0.750 | 0.745 | 0.746 |
| Nested-Loop | 0.865 | 0.806 | 0.702 | 0.794 |
| Overall | 0.767 | 0.795 | 0.750 | 0.775 |

The overall total-time ratio is **0.775**, corresponding to a **22.5% reduction** in the total TBFV cost.

### RQ3: Verification-Result Preservation

RQ3 evaluates whether the verification results are preserved after applying FSF-guided slicing.

| Category | Tasks | Comparable Tasks | Inconclusive Tasks | Soundness Agreement | Completeness Agreement |
|---|---:|---:|---:|---:|---:|
| Branched | 339 | 333 | 6 | 100% | 100% |
| Sequential | 137 | 133 | 4 | 100% | 100% |
| Single-path-Loop | 57 | 53 | 4 | 100% | 100% |
| Multi-path-Loop | 104 | 104 | 0 | 100% | 100% |
| Nested-Loop | 103 | 95 | 8 | 100% | 100% |
| Overall | 740 | 718 | 22 | 100% | 100% |

A task is regarded as comparable only when both the original program and the corresponding slice produce definite TBFV results. Inconclusive tasks are not used in the agreement calculation.

## Tool

[FSF-Slicer](Tool/) accepts Java source and either a dataset `.fsf.txt` file or a YAML specification. Use Python 3.12 and a JDK with `java` and `javac` on your PATH. Run the following commands from the repository root.

### Installation

On macOS or Linux, create and activate a virtual environment.

```sh
python3 -m venv .venv
. .venv/bin/activate
```

On Windows PowerShell, use these commands instead.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

Install the package and check the environment.

```sh
python -m pip install ./Tool
fsf-tbfv doctor
```

### Run a dataset example

```sh
fsf-tbfv analyze --java FSF-Slicer-Dataset/Branched3/Abs_Original/Abs_Original.java --fsf FSF-Slicer-Dataset/Branched3/Abs_Original/Abs_Original.fsf.txt --output demo-output
```

Open `demo-output/report.html` to compare the original method and its slices. The same directory contains `report.json` and the generated Java files under `slices/`.

Run `fsf-tbfv --help` to list commands. See [Reproducibility](REPRODUCIBILITY.md) for a paired benchmark. These commands generate fresh measurements for supported inputs. The tables above summarize the archived workbooks.

The current implementation targets the scalar Java subset used in the experiment. Complex data structures, object graphs, recursion, interprocedural symbolic execution, string semantics, and complex library calls are not fully supported and may produce inconclusive results.

## License

The prototype tool is released under the MIT License. See `Tool/LICENSE`.

## Citation

Please cite the accompanying manuscript if you use this artifact:

```bibtex
@article{FSFSlicerTBFV,
  title   = {FSF-Guided Program Slicing for Testing-Based Formal Verification of Functional Soundness and Completeness},
  author  = {Anonymous},
  journal = {Under Review},
  year    = {2026}
}
```

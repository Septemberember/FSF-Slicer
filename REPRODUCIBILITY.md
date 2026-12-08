# Reproducibility and Experimental Configuration

This document describes the hardware and software environment, random seeds, input bounds, stopping rules, and scenario-validation procedure for reproducing FSF-Slicer runs.

> **Version scope.** The historical setup below describes the reported experiments.
> The example and benchmark commands run the current prototype in `Tool/` and generate fresh results. [Tool instructions](Tool/README.md)

## 1. Hardware and software environment

We conducted the experiments on a Dell PowerEdge R760 server equipped with an Intel Xeon Gold 5418Y processor and 128 GiB of DDR5 ECC memory, running Ubuntu Server 26.04 LTS. The FSF-Slicer prototype used Python 3.12.14, `javalang` 0.13.0, OpenJDK 26, and `z3-solver` 4.12.2.0.

We allocated eight dedicated physical CPU cores and 32 GiB of memory to the timing runs. For each task, we ran the original program and its corresponding slice on the same server and repeated the paired measurement ten times under identical input bounds, solver settings, and stopping criteria. We retained the individual runtimes as raw data and used them to produce the reported timing tables.

The historical implementation constructed the PDG using custom intraprocedural analysis with javalang as the parsing front end and compiled the slices with the JDK. Timing comparisons require sequential execution on the same host with fixed software versions and resource allocation.

## 2. Random seeds and test selection

Test inputs are obtained from satisfying Z3 models without application-level random sampling. The implementation retains the Z3 4.12.2 default seeds, `smt.random_seed = 0` and `sat.random_seed = 0`. Set `PYTHONHASHSEED=0` before execution and keep the source revision, scenario order, and analysis settings fixed. Generated inputs and path conditions are recorded in `report.json`.

## 3. Input bounds and iterative test generation

For this reproduction protocol, set numeric input bounds to the inclusive interval `[-500, +500]` in the FSF YAML file, restricted to values representable by the declared Java type. Boolean and character inputs retain their declared logical and character domains. Let `B` denote the conjunction of the input-domain constraints. For a functional scenario `(T,D)`, the first test case satisfies `B ∧ T`. After exploring completed paths with conditions `C1, ..., Ck`, generate the next test case by solving:

```text
B ∧ T ∧ ¬C1 ∧ ... ∧ ¬Ck
```

The bounds remain fixed throughout execution. Each test produces a path condition and an output state representation. Scenario coverage is established when the completed path conditions cover all inputs satisfying `B ∧ T`. Verification judgments apply to this bounded domain. Retain the complete FSF file, including input bounds and any output bounds used for functional completeness.

## 4. Stopping rules

The defaults for the historical protocol are listed below. Record any overrides in the FSF file.

| Setting | Default | Meaning |
|---|---:|---|
| `max_paths` | 128 | Maximum test-generation iterations per scenario and program |
| `max_loop_iterations` | 128 | Total loop-iteration budget per concrete execution, including nested loops |
| `solver_timeout_ms` | 10000 | Timeout for each SMT query |
| `compile_slices` | `true` | Compile each reconstructed Java slice |
| `compare_original` | `true` | Analyze the original program and its slice with the same specification and limits |

Test generation terminates when the remaining input constraint is unsatisfiable, the path budget is exhausted, the solver returns an inconclusive result, or a repeated symbolic path is detected. Exceeding the loop budget truncates the affected execution. Only completed, supported paths contribute to coverage. Coverage, functional soundness, and functional completeness are reported separately; definitive judgments require the corresponding verification obligations to be established.

## 5. Scenario-validation procedure

The historical protocol checked scenario definitions before slicing and verification.

1. Check method selection, variable declarations and types, and expression syntax. The testing condition `T` may reference only inputs, and the defining condition `D` must reference at least one configured output.
2. Check satisfiability and pairwise exclusivity of testing conditions within the input bounds. Unsatisfiable or overlapping testing conditions are validation errors.
3. Check input-domain coverage by the scenario family and overlap between defining conditions with matching output-variable sets. Detected coverage gaps and defining-condition overlaps are reported as warnings.

Validation errors block analysis. Review the intended input/output relation, boundary cases, and validation diagnostics before finalizing each Java/FSF pair. Retain errors and warnings with the results and run the standard pipeline without `--force`.

## 6. Reproduction commands and retained records

Run these commands from the repository root on Linux or macOS. The [Tool instructions](Tool/README.md) give the Windows equivalents.

```sh
cd Tool
./install.sh
export PYTHONHASHSEED=0
.venv/bin/fsf-tbfv doctor
.venv/bin/fsf-tbfv analyze \
  --java examples/Calculator.java \
  --fsf examples/calculator_full.fsf.yaml \
  --output calculator-output
.venv/bin/python scripts/reproduce_table1.py --output cube-table-output
```

The calculator uses the input bounds in its bundled specification. The Table 1 script checks each cube-sum specification independently with the positive input bound `1..784`. The expected soundness and completeness pairs are `sound/complete`, `sound/incomplete`, `unsound/complete`, and `unsound/incomplete`. Rows 2 and 4 allow the unreachable output 8. The script writes the effective specifications, reports, witnesses, and fresh measurements.

The sample benchmark runs repeated paired measurements for the bundled scenarios.

```sh
.venv/bin/fsf-tbfv benchmark --manifest examples/benchmark.yaml \
  --modes fsf,backward --repeats 2 --seed 2026 --output benchmark-output
```

The benchmark writes task-level records and aggregate summaries. The published verification-cost results are in [rq2.xlsx](Experimental-results/rq2.xlsx). For new timing comparisons, retain the source revision, environment, Java source, FSF YAML, generated slices, reports, and individual measurements before averaging.

## 7. Sampling, paired comparisons, and confidence intervals

### Sampling units and task selection

The analysis set contains 250 programs and 740 scenario-specific tasks across five control-flow categories. The [program manifest](Experimental-results/program_manifest.csv) records categories and scenario counts, and the [task manifest](Experimental-results/task_manifest.csv) links each task to its program. A program–scenario pair is the evaluation unit; scenarios from the same program and repeated runs of the same task are dependent observations. Use a fixed task set for paired comparisons and report exclusions by reason. Interpret results within this benchmark's structural coverage.

### Paired measurements and aggregation

Match original-program and slice measurements by `program_id`, `task_id`, and `repetition`, using identical specifications, input bounds, and analysis settings. For each timing metric, average the ten repetitions separately for the original program and its slice, then calculate the task-level slice/original ratio and the paired difference in milliseconds. Report absolute times and within-task standard deviations alongside ratios. Category and overall estimates are arithmetic means of task-level values, so overall estimates weight categories by their task counts. Comparisons between slicing methods use the same eligible tasks and metric definitions.

### Confidence-interval procedure

Estimate 95% confidence intervals using 2,000 program-cluster bootstrap resamples with bootstrap seed `0`. Sample program identifiers with replacement, retaining all associated scenarios, repetitions, and paired measurements. Recompute the task-weighted estimate in each resample and take the 2.5th and 97.5th percentiles as interval endpoints. For method comparisons, bootstrap the paired differences using identical sampled programs for both methods. This [cluster-bootstrap procedure](https://doi.org/10.1111/j.1467-9868.2007.00593.x) accounts for multiple scenarios from the same program; where related variants are identified, additionally assess sensitivity to clustering by program family.

### Records and analysis support

The published workbooks cover [program-scale reduction](Experimental-results/rq1.xlsx), [verification cost](Experimental-results/rq2.xlsx), and [verification-result preservation](Experimental-results/rq3.xlsx). The [`cluster_interval` function](Tool/fsf_tool/benchmark.py) provides program-cluster bootstrap support for task-level metric rows grouped by `program_id`. The benchmark command above exports the repeated runs. Retain the source revision, eligible task identifiers, exclusions, bootstrap seed, point estimates, and interval endpoints with each statistical summary.

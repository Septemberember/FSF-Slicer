# FSF-Slicer

FSF-Slicer builds executable Java slices for testing-based formal verification (TBFV). It accompanies *FSF-Guided Program Slicing for Testing-Based Formal Verification of Functional Soundness and Completeness*.

A Functional Scenario Form (FSF) pairs an input condition `T` with an expected outcome `D`. For each scenario, FSF-Slicer checks the original method and its slice against the same specification.

## Repository

[**FSF-Slicer-Dataset**](FSF-Slicer-Dataset/) pairs 250 Java programs with their specifications. The 740 scenarios cover five control-flow categories, from sequential code to nested loops.

[**Tool**](Tool/) contains the [MIT-licensed](Tool/LICENSE) slicer and verifier. The `fsf-tbfv` command generates Java slices and reports on program size, verification time and verification results.

[**Experimental-results**](Experimental-results/) contains the current run records, archived Slicer4J and JavaSlicer comparisons, an independent JVM replay and reference workbooks for Tables 2–4.

## Verification results

In the [version 2.2.0.dev5 run](Experimental-results/Current-tool/), TBFV gave the same definite soundness and completeness judgments for the original and its slice in **613 of 642 measured scenarios**. These judgments held across all ten repetitions.

A separate [JVM replay](Experimental-results/Independent-JVM-Verification/) compared archived 2.0.1 slices with their originals across 159 scenarios. Outcomes matched for **all 12,462 input pairs** tested in the integer range [−100, 100].

The [reproduction guide](REPRODUCIBILITY.md) shows how to install the tool, run a dataset example and check the saved results.

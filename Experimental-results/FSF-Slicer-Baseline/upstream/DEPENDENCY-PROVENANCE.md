# Slicer4J source dependencies

The revisions below are recorded in `../validation/software.json`. Both repositories contain the full tracked source at their recorded commit and preserve all original files, comments, configuration, and repository metadata present at those revisions.

| Path | Revision | Git coverage |
| --- | --- | --- |
| `DynamicSlicingCore/` | `064a813c8be03bfc7ec634d06657a8533cfeae7f` | Complete history through all four advertised branches. The remote advertised no tags. |
| `FlowDroid/` | `14f5487dcb016a8f27790a03285208e14d67a359` | Shallow checkout of the exact build revision `mandoline-2.10.0`. The full-history transfer did not complete. |

The author's Slicer4J `Slicer4J/pom.xml` references `ca.ubc.ece.resess:slicer.dynamic:1.0.0`. `DynamicSlicingCore/core/pom.xml` references `soot-infoflow:2.10.0-mandoline`, and its original `.github/workflows/maven.yml` builds that module from the `resess/FlowDroid` fork before building Core. Slicer4J itself also declares `soot-infoflow:2.10.0`. This dependency folder preserves the upstream configuration at both source revisions. [DynamicSlicingCore source](https://github.com/resess/DynamicSlicingCore/commit/064a813c8be03bfc7ec634d06657a8533cfeae7f) · [FlowDroid source](https://github.com/resess/FlowDroid/commit/14f5487dcb016a8f27790a03285208e14d67a359)

`DynamicSlicingCore/DynamicSlicingLoggingClasses/DynamicSlicingLogger.jar` is an author-tracked binary. Its SHA-256 is `e97ab2a5b77bc16183a5cc2abbcbd4815f25e68a0720b98f8310bf9d8ae35572`, matching `../validation/toolchain-checks.json`.

FlowDroid's `.gitmodules` identifies the `DroidBench` Android test repository. The Git tree pins it at `ddbd50c68dde18e1f6b75bfa13c617f986ba9e46`. The submodule download did not complete. The authors' Maven workflow builds the `soot-infoflow` module without these optional Android benchmarks. [Pinned DroidBench test suite](https://github.com/secure-software-engineering/DroidBench/commit/ddbd50c68dde18e1f6b75bfa13c617f986ba9e46)

Both checkout tips were checked against the public upstream branch refs and the experimental record. `git fsck --full --no-dangling` passed for both copies, and both worktrees are clean.

# Slicer4J dependencies

The recorded build used Java 8 and Maven. Build FlowDroid's `soot-infoflow` module from the `mandoline-2.10.0` branch before DynamicSlicingCore, then build Slicer4J. Use the [pinned revisions](UPSTREAM-SOURCES.md) to select the source files.

The [toolchain checks](../validation/toolchain-checks.json) record SHA-256 `e97ab2a5b77bc16183a5cc2abbcbd4815f25e68a0720b98f8310bf9d8ae35572` for `DynamicSlicingLogger.jar`. The [archived sources](https://github.com/Septemberember/FSF-Slicer/tree/940cdb330970c15bd26c66561e8107808438f28a/Experimental-results/FSF-Slicer-Baseline/upstream) include the logger and Maven configuration.

FlowDroid references [DroidBench](https://github.com/secure-software-engineering/DroidBench/tree/ddbd50c68dde18e1f6b75bfa13c617f986ba9e46) for optional Android tests. The snapshot omits that test suite. The [recovery archive](https://github.com/Septemberember/FSF-Slicer/blob/940cdb330970c15bd26c66561e8107808438f28a/Experimental-results/restore-upstream.zip) preserves the submodule declaration and executable file permissions.

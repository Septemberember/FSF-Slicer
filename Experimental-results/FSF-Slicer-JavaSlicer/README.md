# JavaSlicer baseline

Use the [official JavaSlicer release](https://github.com/mistupv/JavaSlicer/releases/tag/1.3.1) and OpenJDK version specified in [run_config.json](../run_config.json). The two FSF-Slicer adapters in [scripts/static-native](scripts/static-native/) slice from all return statements in a target method and format the resulting Java source.

## Run an example

Run this standalone example from this directory in a POSIX shell. It requires JDK 17 or later.

```sh
jar=upstream/releases/1.3.1/sdg-cli.jar
src=../../FSF-Slicer-Dataset/Branched3/AbsSeq_Mutant1/AbsSeq_Mutant1.java
out=$(mktemp -d)
javac -proc:none -cp "$jar" -d "$out/classes" scripts/static-native/*.java
java -cp "$out/classes:$jar" FullSourceTools jsysdg "$src" Abs "$out/raw" "$out/graph"
java -cp "$out/classes:$jar" CanonicalSource "$out/raw/AbsSeq_Mutant1.java" "$out/slice/AbsSeq_Mutant1.java"
cat "$out/slice/AbsSeq_Mutant1.java"
```

For the standalone CLI, run `java -jar upstream/releases/1.3.1/sdg-cli.jar --help`. See the [author guide](upstream/releases/1.3.1/README.md), [release source](upstream/releases/1.3.1/JavaSlicer-1.3.1.zip), [license](upstream/releases/1.3.1/LICENSE) and [Wiki](upstream/JavaSlicer.wiki/). The [develop snapshot](upstream/JavaSlicer-develop-8ecbf79.zip) includes additional examples and is separate from the release JAR.

For historical slices and validation records, use the [complete archived baseline snapshot](https://github.com/Septemberember/FSF-Slicer/tree/5fe6163dfbd9b901e3622a81dc728f67f05bdd38/Experimental-results). Run `python3 Experimental-results/verify_baselines.py` from that snapshot’s repository root.

# Slicer4J 原始版本索引

| 目录 | 来源和对应版本 |
| --- | --- |
| `Slicer4J/` | `resess/Slicer4J`，实验所用提交 `68f415a3d5cf8731dc2e43a83ffe14af376c887a`。包含作者提交的 Java 源码、Maven 配置、模型、脚本、示例、基准、工作流、许可证和引用信息。 |
| `DynamicSlicingCore/` | `resess/DynamicSlicingCore`，实验所用提交 `064a813c8be03bfc7ec634d06657a8533cfeae7f`。包含动态切片核心、模型及作者提交的日志组件 JAR。 |
| `FlowDroid/` | `resess/FlowDroid` 的 `mandoline-2.10.0`，实验所用提交 `14f5487dcb016a8f27790a03285208e14d67a359`。 |
| `Slicer4J.wiki/` | 作者的 GitHub Wiki，提交 `805f97b516345fb25747f619248d99504842d58b`。 |

作者的构建说明要求使用 Java 8，并用 Maven 先构建 DynamicSlicingCore，再构建 Slicer4J。工具的 Maven 配置包含 FlowDroid `soot-infoflow` 依赖。上游源码使用历史实验记录中的版本。 [作者构建说明](Slicer4J/README.md) · [Slicer4J Maven 配置](Slicer4J/Slicer4J/pom.xml) · [DynamicSlicingCore Maven 配置](DynamicSlicingCore/core/pom.xml) · [FlowDroid Maven 配置](FlowDroid/pom.xml) · [作者 Wiki](Slicer4J.wiki/Home.md)

作者通过 GitHub 仓库提供源码与构建方法。Slicer4J 的 GitHub Releases 没有发布条目。实验当时使用的本地构建件可以按历史清单识别。 [Slicer4J 原始仓库](https://github.com/resess/Slicer4J) · [历史工具版本](../validation/software.json) · [历史二进制校验值](../validation/toolchain-checks.json) · [源码和 Git 历史核验](Slicer4J.provenance.json)

作者的 Slicer4J 树保留了 `benchmarks/defects37/bug` 和 `benchmarks/inpress-case8/bug` 两处 Git 引用。该版本未提供对应的 `.gitmodules` 地址，两处引用保留原样。仓库中实际提交的基准 JAR 和结果文件随源码保存。 [依赖来源及测试子模块说明](DEPENDENCY-PROVENANCE.md)

# JavaSlicer 原始版本索引

| 目录 | 来源和对应版本 |
| --- | --- |
| `JavaSlicer-1.3.1/` | `mistupv/JavaSlicer` 的正式 `1.3.1` 标签，提交 `baae107dd571f5b9bb936b9a6920b974a9220a83`。包含作者的 Java 源码、Maven 项目、持续集成配置、测试用例和许可证。 |
| `JavaSlicer-archived-source/` | 历史实验的工具清单记录的上游 `develop` 提交 `8ecbf79b6fa5d8f662f9115b5752f0996143b623`。单独保存以便查阅当时记录的源码。 |
| `JavaSlicer.wiki/` | 作者的 GitHub Wiki，提交 `69175ceb3751dcdb1171c399591dfba72e0c817a`。 |
| `releases/1.3.1/` | 作者发布的 `sdg-cli.jar`、GitHub 发布资料，以及从正式标签导出的源码 ZIP 和 tar.gz。 |

正式标签与历史源码清单记录了两个提交。复跑使用 `sdg-cli.jar`，历史实验记录的 SHA-256 为 `7aa0a2246a20c6304e934790a6f912d8204e792c50b90fe8bcb2d1cfdd93fa48`。[作者仓库](https://github.com/mistupv/JavaSlicer) · [官方 1.3.1 发布页](https://github.com/mistupv/JavaSlicer/releases/tag/1.3.1) · [历史工具记录](../criteria-and-inputs/criterion.json) · [发布件来源及校验](releases/1.3.1/asset-provenance.json)

两个源码目录均保存对应提交的完整文件树，并以浅检出固定版本。公开分支和标签记录在 [上游 Git 引用表](JavaSlicer-public-refs.tsv)。

源码入口为各版本的 `README.md` 和顶层 `pom.xml`。`sdg-core/` 是切片和依赖图实现，`sdg-cli/` 是命令行模块，正式标签的测试样例在 `sdg-core/src/test/`，历史源码快照另有 `examples/`。作者原样提交的文档、配置和注释均随对应源码保存。 [正式版本说明](JavaSlicer-1.3.1/README.md) · [正式版本 Maven 配置](JavaSlicer-1.3.1/pom.xml) · [作者 Wiki](JavaSlicer.wiki/Home.md)

如果从实验包根目录运行既有工具，可显式指定这份 JAR。

```sh
python3 scripts/rerun_static.py --jar upstream/releases/1.3.1/sdg-cli.jar --output /tmp/fsf-javaslicer-static
```

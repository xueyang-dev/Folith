# 可选 TM 评分器

本扩展只计算字符多重集上界和与 CPython SequenceMatcher 对齐的分值。Python 决定语言和资格、Unicode 规范化、候选窗口、扫描预算、堆和剪枝、取整、上下文与排序。扩展不接收路径，也没有读写接口。普通源码环境无需 Rust。首次模糊查询时找不到扩展会使用 Python，二进制加载异常还会写入警告。

## 本地和发布验证

在目标平台的 Python 3.11 打包虚拟环境安装项目依赖、pytest 和 maturin==1.17.3。使用本机架构的 Rust stable，Windows x64 使用 MSVC。以下命令从仓库根目录运行。构建脚本只安装这次在新临时目录中生成的 wheel。

```sh
python scripts/build_tm_native.py
python -m pytest -q tests/tm_native_equivalence_test.py tests/tm_fuzzy_matching_test.py tests/tm_snapshot_reuse_819_test.py
```

使用同一解释器运行现有 Qt 打包流程，macOS 为 scripts/build_qt_desktop.sh，Windows 为 scripts/build_qt_windows.ps1。PyInstaller 跟随 tm_native.py 中的静态 import，无须另加 hidden import。实际验证在冻结包里进行，源码环境的 wheel 不得代替包内二进制。

```sh
python scripts/tm_frozen_probe.py dist/qt-desktop/Folith.app/Contents/MacOS/Folith
python scripts/tm_frozen_probe.py dist/qt-windows/Folith/Folith.exe
```

每个平台分别执行对应命令。测试副本使用独立临时数据目录。默认生成 5 万条散文；可用 --tm 指定本机文件，需至少 101 条可用长句。每轮换段前等待 60 ms，计时从 select_segment 开始，到首张可见候选的译文标签收到 Paint 事件为止。预热一段后计算 100 次的 P95，报告三轮结果。检查两类实际原生调用次数，计时后对照 Python 的卡片内容、顺序和截断标识。该探针不测屏幕扫描输出或高速连按取消。

发布候选若缺少扩展、任一计算路径未调用或结果不一致，应停止发布。热查询和换段到首次可见的 P95 三轮中位数均要求不超过 100 ms。另对照主线检查短句热查、冷启动和首次查询 P95，三轮中位数增幅不超过 5% 或绝对增加不超过 10 ms。峰值 RSS 仅接受不超过 5% 的增长。真实桌面启动和内存比较仍需在目标机器独立验证，不能用模块导入替代。

## 本地验证记录

macOS arm64、CPython 3.11.3、PySide6 6.11.2。以 e41b7ec0、accfab5b 和安装扩展的评分分支为对照。5 万条散文、5 千条短句均来自 tm_fuzzy_performance_test.py，种子 1211 抽样，limit=5。短句和散文各预热一次、每轮 100 次，三轮取中位数。主线散文超限，不能作为命中缓存的热查询基线。三组首次查询分别用新进程加载 5 万条库，每轮 10 次，P95 按最近秩即最大值，峰值 RSS 取每轮最大值后取三轮中位数。

| 指标 | 主线 | 紧凑索引 | 紧凑索引 + Rust |
|---|---:|---:|---:|
| 5 千短句热查 P95 ms | 11.05 | 11.34 | 2.47 |
| 5 万散文热查 P95 ms | 无缓存命中 | 200.20 | 13.39 |
| 5 万首次查询 P95 ms | 672.79 | 671.15 | 526.21 |
| 5 万首次查询进程峰值 MiB | 201.97 | 187.06 | 187.08 |

独立的 PyInstaller 冻结包三轮首次可见 Paint P95 分别为 23.07、22.41、29.51 ms。每轮初筛调用 101 次、精排调用 39,337 次，100 次换段的卡片及截断状态与 Python 一致。该值包括预热后的检索、回调、布局和绘制，未计入应用启动。主线同口径冻结包、Windows、安装包大小差值和 CI 增量时间均未测。

源码 Qt 冷启动另用三个版本交替运行 qt_client.py --smoke，offscreen 平台，每次使用新的数据目录、日志目录和进程。从启动子进程计至窗口构造后生成结果文件，每轮各 10 次，三轮 P95 中位数为 1100.44、1099.29、1110.71 ms。评分版本相对主线增幅 0.93%。未清操作系统文件缓存，未测冻结应用从启动到真实主窗口首次绘制。

# Folith 的 Rust 原生加速计划

2026-12-30 · 基于 [0.9.2 主线 d02fdc90](https://github.com/xueyang-dev/Folith/tree/d02fdc9017cf834d1cb7501d90fca328dc0d063e) · 未来工程提案，未绑定发布版本。

本计划由[性能路线图 #660](https://github.com/xueyang-dev/Folith/issues/660) 跟踪，列入 [1.0 后的规划](https://github.com/xueyang-dev/Folith/milestone/32)。[TM 初筛 #1211](https://github.com/xueyang-dev/Folith/issues/1211) 和[术语匹配 #1212](https://github.com/xueyang-dev/Folith/issues/1212) 分别评估。只有通过验收的原型才进入[双平台编译与发布 #1213](https://github.com/xueyang-dev/Folith/issues/1213)。

**保留 Python / Qt 主体。下一步先解决长句翻译记忆库（TM）的索引复用，再决定是否用 Rust 编译模糊检索的第一轮筛选。** 术语质检先用已有索引消除重复扫描，之后单独评估。两条路径都允许在 Python 方案达标时结束。

## 为什么现在这样排

0.8.6.1 审计时，工作台换段会重复加载 TM 和建索引。[#819](https://github.com/xueyang-dev/Folith/issues/819) 已解决可缓存索引的复用问题。0.9.2 的[工作台](https://github.com/xueyang-dev/Folith/blob/d02fdc90/folith/qt/views.py#L4711-L4766)在后台查前五条候选。现在要分清三个耗时来源。

| 本机测量 | 对下一步的影响 |
| --- | --- |
| 5 万条短句，热查询 P95 为 12.9 ms，20 次全部命中缓存 | 保留现有路径，作为回归对照。 |
| 5 万条合成散文，索引估算 88.4 MiB。默认 64 MiB 下 6 次查询重建 6 次。仅在实验中放宽至 96 MiB，后 5 次中位数从 620.3 降到 133.4 ms | 先控制索引占用并验证复用。只改评分函数仍会反复加载和建索引。 |
| 同一散文库直接复用索引，60 次查前五条的 P95 为 172.6 ms。采样中字符计数上界 `quick_ratio` 最耗时 | 即使已复用索引，长句仍值得试验批量筛选。60 次均触发部分检索，不能再靠降低扫描预算提速。 |
| 32 段批量质检，词表从 1,000 增至 5,000 条，预热后中位数从 93.1 增至 469.3 ms。后者一批重建 32 次译名归属索引 | 优先复用批次内数据。把整个术语判断逻辑搬进 Rust 会保留重复工作。 |

详见[基准、样本限制和复现方法](rust-native-baseline.md)。这些是 macOS 合成负载的局部耗时。真实长任务还受模型响应、重试和调度影响，参见[历史任务归因](translation-bottleneck-audit.md)。这里不预测整书翻译提速比例。

## 近期工作，沿用 Python

### 1. 先确认哪些 TM 值得加速

- 在短句、长句、重复样板和可用的真实双语 TM 上，分开记录首次打开、连续换段、修改后首查。采集加载、建索引、筛选、精排、候选显示的耗时，以及缓存命中、超限次数、实际峰值和稳定内存。单独记录从选段到候选可见的时间，后台检索耗时不能直接当作界面卡顿。
- 对照[现有快照缓存](https://github.com/xueyang-dev/Folith/blob/d02fdc90/folith/engine/tm_snapshot.py#L161-L232)，先测减少索引中重复文本的保留量能否让长句库在现有预算内复用。核对估算值与实际驻留内存，保留超限时仍能查询的行为。96 MiB 只用于定位，暂不改变默认上限。
- 沿用上次审计提出的 **5 万条 TM 热查询 P95 ≤ 100 ms** 作为讨论目标，口径为 `TmSnapshotCache.candidates(limit=5)`、已命中缓存。它不是现有 CI 断言。用相同查询在两平台各做至少 3 轮、每轮至少 100 次，按语料分别报告。若实际常用语料达标，或慢在加载、排队、绘制，停止该路径的 Rust 工作。

### 2. 并行可做的术语 QA 优化

沿用 [#822](https://github.com/xueyang-dev/Folith/issues/822)。[批量质检](https://github.com/xueyang-dev/Folith/blob/d02fdc90/core.py#L3213-L3430)已复用归一化词表和编译模式。[冲突刷新](https://github.com/xueyang-dev/Folith/blob/d02fdc90/folith/engine/glossary_ops.py#L1640-L1689)还用到了 `source_hit_entry_indexes`，可以对照这条路径验证批量筛选。

1. 将 `preferred_owner_index` 提到批次级构建，保留全表译名归属关系。对源文预筛后按原词表顺序核验命中项。网址遮蔽改变源文时重新判断。分别量化保留项遮蔽和 `partial_leak` 的开销，避免混算成匹配器收益。
2. 对 1 万段配 1,000 和 5,000 条以上词表，比较冷启动、热批次、全书 QA 的 CPU、墙钟和峰值内存。覆盖中英文、高低命中、词表修订、大小写、词形、别名、中文嵌套、保留项、章节与段落例外、概念决策。逐项比对问题内容、顺序、证据位置和交付阻断结果。
3. 只有剩余耗时集中在多词字面扫描时，才比较现有前缀树、现成多模式匹配库和 Rust。候选可多报、不可漏报。让 Python 保留词形、边界、作用域及最终裁决。若主要开销仍是规则判断或初始化，结束原生试验。

## 第一个 Rust 原型如何做

**范围限定在 [`_tm_fuzzy_scores` 第一阶段](https://github.com/xueyang-dev/Folith/blob/d02fdc90/folith/engine/tm_store.py#L420-L455)。** 先比较当前实现、优化后的 Python 和等价原生实现。[RapidFuzz 的 ratio](https://github.com/rapidfuzz/RapidFuzz/blob/main/src/rapidfuzz/fuzz_py.py#L63-L114) 使用归一化 Indel 相似度，替换现有精排会改变候选评分。需要改变排序算法时另做质量评估。

1. **接口。** Python 负责规范化、长度窗口、扫描次序与预算。每次查询批量传入查询串、窗口内规范化文本及位置。Rust 按 Unicode 码点计算字符多重集交集与相似度上界，返回与原扫描顺序一致的结果。先保留 Python 的堆筛选、同分处理、`SequenceMatcher.ratio()` 精排和上下文判断。计入跨语言传参、复制和返回成本，避免逐条调用扩展。
2. **编译。** 在独立实验目录建一个 [PyO3 扩展](https://www.maturin.rs/tutorial.html)，保留根项目的 setuptools。使用 [maturin](https://www.maturin.rs/distribution.html) 在桌面构建解释器下执行 `maturin build --release --locked -i <python>`，安装本次生成的 wheel。记录 Rust 工具链、依赖锁和构建耗时。仅在持有 Rust 自有数据的计算区间[释放 GIL](https://pyo3.rs/main/parallelism.html)，继续使用现有后台任务。
3. **等价性。** 对照 Python 逐条比较候选、顺序、整数分、上下文冲突和精确匹配优先级。包括空结果、同分、重复字符、组合字符以及临界阈值。核对 `scan_truncated`、`reason`、`evaluated`、`scanned`、`window_size`。默认扫描 6,000 条、精排 400 条的预算保持一致。复用 `tm_fuzzy_matching_test.py`、`tm_fuzzy_performance_test.py` 和 `tm_snapshot_reuse_819_test.py`。
4. **决定是否发布。** 建议仅在双平台结果完全一致、目标长句库热查询 P95 达到 100 ms 以内、候选显示时间稳定改善，且短句、冷启动与内存没有可重复退化时推进。若只在函数微基准获益，保留 Python 并记录结果。

## 发布和退出

按[桌面发布流程](https://github.com/xueyang-dev/Folith/blob/d02fdc90/.github/workflows/release-validation.yml)在 macOS、Windows 的 Python 3.11 环境各自编译和安装 wheel，再由 [PyInstaller](https://github.com/xueyang-dev/Folith/blob/d02fdc90/packaging/folith-qt.spec) 收入应用。验证冻结包确实调用扩展，覆盖打开旧项目、快速换段、撤销 TM、切换语言、关闭重开，记录包体和构建耗时。源码安装和普通用户无需本地 Rust 工具链。

在无扩展环境跑同一套 Python 路径。带扩展的候选包若加载失败，应阻止该包发布。发生结果偏差或崩溃时撤回扩展、用原 Python 路径重打包。扩展不写项目文件，不改变 TM 格式、任务状态或交付快照。

**维持现有实现的范围**包括 Qt 界面、模型通信与调度、任务持久化、PDF/OCR 和文档导出。若后续实测出现独立 CPU 热点，再按具体函数评估。当前没有建立独立 Rust Core、替换整个桌面技术栈或把 Rust 加入普通安装依赖的计划。

# Folith 0.8.7 发布说明（草稿）

状态：**草稿，未发布、未打标签。** 基线 `origin/main` = `572a942a`（2026-12-12）。本文件只写该基线上**已合入**的 milestone「v0.8.7 · 专业 CAT 互操作与迁移」改动；未合 PR 列在文末「待合」，合入后再补。

本版主题是**专业 CAT 互操作与迁移**：在 Folith 里提供 XLIFF 1.2/2.0、SDLXLIFF、MQXLIFF 双语文件的受限导入、编辑与写回，补齐工作台的相同原文传播，并收尾一批长文档、性能与 QA 问题。

> **口径先行：CAT 互操作尚未经真人译员在 Trados Studio / memoQ 中实测。** Gate 6（三类真人译员试用）已按维护者 2026-12-12 的决定移到 1.0 前（#902）。本版不得对外说「支持 CAT 格式」「支持 XLIFF 2.0」「已通过 Trados / memoQ 验证」。

## 版本变化

见 [CHANGELOG](../CHANGELOG.md) 的 0.8.7 条目。

## CAT 互操作与迁移

### XLIFF 1.2

- 导入、编辑可写段、按外部 id 写回译文、重开保留人工译文；不写译文时原字节导出，未改往返不新增结构差异（#787 核心、#801 导入/导出接线）。
- 锁定段与 `translate="no"` 保持只读，写回拒绝覆盖；改译后自动撤销旧的核准/状态，避免把失效核准带回去（#805）。
- 支持边界与 Gate 2 记录：[docs/v0.9.0-acceptance/support-boundary.md](v0.9.0-acceptance/support-boundary.md)、[gate-2-cat-roundtrip.md](v0.9.0-acceptance/gate-2-cat-roundtrip.md)。Gate 2 的 1.2 自动化记录为 68 passed（darwin + offscreen，基线 `ba6055e0`）。

### XLIFF 2.0（受限，仅合成夹具）

- 识别 OASIS `xliff:document:2.0` 与字面 `version="2.0"`：多 `<file>`、多 `<segment>`、`translate="no"` 继承、`ph` / `cp` / `pc` / `sc`+`ec` / `sm`+`em`、`notes` / `skeleton` / `originalData` 保留；未改导出原字节，改译只写 target 子树与 `segment@state` 白名单差异（#895）。
- 显式拒绝：未知容器命名空间、`<ignorable>`、缺 id / 语言、未知 `state` / `subState`、损坏 XML、2.x 其他版本等。
- **没有官方 XLIFF 2.0 XSD 校验**，没有真实 2.0 语料，没有 Trados / memoQ 回读。Gate 2 的 2.0 自动化记录为 34 passed（darwin + offscreen）。

### SDLXLIFF

- 按 `http://sdl.com/FileTypes/SdlXliff/1.0` 与 `sdl:version="1.0"` 识别，不做扩展名冒充。
- 在四份 Apache-2.0 厂商样本（`QuotesSample`、`SamplePhotoPrinter`、`TTSExample`、`quickplace`）上：未改往返结构差异为空，可写段改译，`Draft` / `Translated` / `ApprovedTranslation` / `ApprovedSignOff` 双向映射并带降级规则，锁定与 `x-sdl-comment` 批注保持只读（#802 / #803 / #804）。
- **未经 Trados Studio 实机回读。** 支持边界：[docs/sdlxliff-support-boundary.md](sdlxliff-support-boundary.md)。Gate 2 的 SDLXLIFF 自动化记录为 29 passed。

### MQXLIFF

- 按字面 `MQXliff` 命名空间识别；在 5 份 MIT 真实导出样本与合成样本上：未改往返差异为空，可写段改译，`mq:status` / `mq:locked` 按边界映射，历史单元与白名单内 `mq:` 容器原样保留（#811 / #815 / #840）。
- **对照实验结论：对照样本不足，暂无法判定。** 缺 memoQ 导出的标准 XLIFF 对照样本，也没有 memoQ 客户端回读；详见 [docs/mqxliff-comparison-experiment.md](mqxliff-comparison-experiment.md) 与 [docs/memoq-support-boundary.md](memoq-support-boundary.md)。Gate 2 的 MQXLIFF 自动化记录为 32 passed。

### 术语与验收

- TBX 术语交换继续作为正式交换格式；Trados 2026 用 `.ttb` 取代 `.sdltb` 的兼容说明已入库（#812，issue #461）。**`.ttb` / `.sdltb` 不读不写**，交换前需在工具外转成 TBX V2 或 xlsx / csv。
- Gate 1–4 的自动化验收记录与逐格式支持边界已入库（#845）；Gate 4 的剩余不变量守护由 #853 补齐，#880 修复 Run 001 暴露的产品缺陷。[support-boundary.md](v0.9.0-acceptance/support-boundary.md) 是外部口径的唯一依据。
- **Gate 5（Windows / macOS 真机）与 Gate 6（三类真人译员）未做。** Gate 6 移到 1.0（#902）；#153 保持开放。

## 工作台与审校

- **相同原文传播**：只读预览（#784）、单事务采用（#800）、工作台「应用」接入采纳事务（#894）；TM 候选刷新移出 GUI 线程并有回归用例（#892）。
- **审校「AI 解读」**：在 0.8.6 的只读入口上，补齐关联实体、历史决策、匹配术语与当前段 TM 提示，并在完成状态行附调用次数与 Token 估算；仍严格白名单、只读、不写交付物（#818，issue #525）。
- **译文表格行级 QA 告警标记**：`⚠` 与审校队列同口径，两条刷新路径都立即生效（#813，issue #780）。
- **交付内容矩阵**：修复内容 × 格式矩阵错位，提升为常驻核心卡片并重排准备页优先级（#839，issue #836）。
- **Run 001 QA 缺陷**：准备页分段被保留、顶栏启动保存选项、未触碰面板不再覆盖交付格式、must-fix 计数与交付清单同源、DOCX 源稿更新只对正文段落对齐、CSV/TBX 术语导入的 BOM / 大小写 / `termStatus` 处理（#880）。

## 长文档、性能与稳定性

- **长文档画像**：按章 / 按长文自适应采样并补章节大纲回退，解决长篇书稿只覆盖开篇的问题；按章滚动的 Book Bible 留到 0.9.1（#848，issue #795）。
- **#454 热点**：打开任务不再同步建增量字数与交付预检，`hide_all` 不再重入；打开 10,000 段任务的中位耗时 652.4 → 76.4 ms（#814）。交付预检的 `script_leak` 全量扫描 139.7 → 12.4 ms、`unresolved_blocking` 20.42 → 1.84 ms、「必须处理」筛选复用缓存（#816 / #837）。
- **#442 删除**：删除后不再在 GUI 线程整库重建卡片；300 任务任务库的最长 GUI 间隙 638.2 → 82.9 ms（#808）。**Windows 真机复测未做**（离屏同路径已验）。
- **#456 交互延迟**：macOS M4 offscreen 上五项合并 p95 为 17.642 / 23.648 / 12.163 / 14.582 / 13.976 ms，均在预算内（#841 记录）；`select_segment` 在同口径万段 S5 上中位 212.10 → 49.87 ms（#896）。**Windows 交互延迟未测，本版不宣称达标。**
- **不变量与并发**：补齐 INV-L5 暂停重启、INV-E6 二进制等价与编辑/术语并发守护（#853）；级联删除先探测 owner 是否存活（#854）。
- **CI**：Linux 全量回归按精确分片并行（#847）；冻结包 g3 失败改为短消息、失败留全量报告并独占执行（#901）；Windows frozen rounds 的探测/超时/日志修复在 #900（待合）。

## 更新提示

- 启动后台检查新版本并在侧栏显示可展开提示，结果按 6 小时 / 15 分钟缓存，隐私模式下静默跳过（#624，issue #518）。
- 设置开关、展开亮点与「稍后」由 #893 补齐（**待合**）。真实 Windows / macOS 客户端未验。

## 边界（本版不作为对外能力宣称）

- **CAT 互操作尚未经真人译员在 Trados / memoQ 中实测**；Gate 6 移到 1.0（#902）。不得说「支持 CAT 格式」「已通过 Trados / memoQ 验证」。
- **XLIFF 2.0** 只有合成夹具上的受限双向；无官方 XSD、无真实语料、无 CAT 回读；2.x 其他版本、`<ignorable>`、CAT 专有扩展不在范围。不得说「支持 XLIFF 2.0」。
- **SDLXLIFF / MQXLIFF** 只在公开样本集上验证，**未经 Trados Studio / memoQ 客户端回读**。
- **MQXLIFF 对照实验：对照样本不足，暂无法判定**；缺 memoQ 标准 XLIFF 对照样本与客户端回读。
- **Windows 交互延迟未测**；#456 保持开放。macOS 数字来自 offscreen，不是原生 Cocoa 窗口验收。
- #151 的已确认/已锁定状态筛选与显式解锁入口未合；#518 的设置开关/展开亮点/「稍后」未合。

## 待合（合入后补）

- **#849**（#793 中文文学体例与污染 QA）
- **#851**（#794 词形归并、核心术语预冻结、INV-T5 守护）
- **#852**（#760 实验性双语 EPUB）
- **#893**（#518 更新提示收尾）
- **#900**（#898 Windows frozen rounds CI 返修）
- **#151 已确认/已锁定状态筛选与显式解锁入口**：尚未实现，合入后补。

这些均未进入本稿的能力与数字；合入后按实际行为、测试与 CI 结果补充。

## 未验与已知问题

- Gate 5 的 Windows / macOS 真机验收未做；#153 保持开放。
- Gate 6 的三类真人译员试用移到 1.0（#902）。
- #442 的 Windows 真机复测未做。
- #518 的真实 Windows / macOS 客户端未验。
- #454 / #442 已修热点在极端数据与真机上的表现，仍以发布前复测为准。
- #849 / #851 / #852 / #893 / #900 与 #151 解锁筛选未合，见上节。

## 发布前核对表

| 项目 | 状态 |
| --- | --- |
| 版本号四处 | **未改**：`pyproject.toml`、`core.py` User-Agent、`folith/ocr_online.py` User-Agent、`tests/smoke_test.py` 断言仍是 0.8.6.1；发布前统一改 0.8.7 |
| 冻结提交上的 CI | **未做**：需在版本号提交上跑一轮全量 + Release Validation |
| macOS arm64 DMG 原生验收 | **未做** |
| Windows x64 安装版 / 便携版原生验收 | **未做** |
| Gate 5 两平台真机记录 | **未做** |
| Gate 6 真人译员试用 | **移至 1.0**（#902），不作为 0.8.7 发布阻断 |
| 支持边界逐句对齐 | 本稿按 [support-boundary.md](v0.9.0-acceptance/support-boundary.md) 写；README / CHANGELOG / 本文件需维护者逐句确认 |
| 未合 PR | #849 / #851 / #852 / #893 / #900 与 #151 解锁筛选；合入后补 |

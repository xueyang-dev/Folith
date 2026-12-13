# Folith 0.8.7 发布说明

代码基线为 `v0.8.7-rc.2`（`fa0d5b66`），之后只改了本文件与 CHANGELOG。本文件只写该基线上**已合入**的 milestone「v0.8.7 · 专业 CAT 互操作与迁移」改动。

本版主题是**专业 CAT 互操作与迁移**：在 Folith 里提供 XLIFF 1.2/2.0、SDLXLIFF、MQXLIFF 双语文件的受限导入、编辑与写回，补齐工作台的相同原文传播、术语与中文文学 QA，并收尾一批长文档、性能与更新提示问题。

> **口径先行：CAT 互操作尚未经真实译者在 Trados Studio / memoQ 中试用。** Gate 6（三类真人译员试用）已按维护者决定移到 1.0 前（#902）。本版不得对外说「支持 CAT 格式」「支持 XLIFF 2.0」「已通过 Trados / memoQ 验证」。

## 版本变化

见 [CHANGELOG](../CHANGELOG.md) 的 0.8.7 条目。

## 重要修复：停顿后「保存并下一段」不提交

在译文框改完后停几秒，草稿会自动保存；此时再按 ⌘↩（Windows 为 Ctrl+Enter），旧版本只跳到下一段，改动停在草稿里，没有提交为正式译文。0.8.6 与 0.8.6.1 也有此问题。0.8.7 起按键会照常提交（#948）。从旧版本升级的用户，请检查仍带草稿的段落。

## CAT 互操作与迁移

### XLIFF 1.2

- 导入、编辑可写段、按外部 id 写回译文、重开保留人工译文；不写译文时原字节导出，未改往返不新增结构差异（#787 核心、#801 导入/导出接线）。
- 锁定段与 `translate="no"` 保持只读，写回拒绝覆盖；改译后自动撤销旧的核准/状态，避免把失效核准带回去（#805）。
- 支持边界与 Gate 2 记录：[support-boundary.md](v0.9.0-acceptance/support-boundary.md)、[gate-2-cat-roundtrip.md](v0.9.0-acceptance/gate-2-cat-roundtrip.md)。Gate 2 的 1.2 自动化记录为 68 passed（darwin + offscreen）。

### XLIFF 2.0（受限，仅合成夹具）

- 识别 OASIS `xliff:document:2.0` 与字面 `version="2.0"`：多 `<file>`、多 `<segment>`、`translate="no"` 继承、`ph` / `cp` / `pc` / `sc`+`ec` / `sm`+`em`、`notes` / `skeleton` / `originalData` 保留；未改导出原字节，改译只写 target 子树与 `segment@state` 白名单差异（#895）。
- 显式拒绝：未知容器命名空间、`<ignorable>`、缺 id / 语言、未知 `state` / `subState`、损坏 XML、2.x 其他版本等。
- **没有官方 XLIFF 2.0 XSD 校验**，没有真实 2.0 语料，没有 Trados / memoQ 回读。Gate 2 的 2.0 自动化记录为 34 passed（darwin + offscreen）。

### SDLXLIFF

- 按 `http://sdl.com/FileTypes/SdlXliff/1.0` 与 `sdl:version="1.0"` 识别，不做扩展名冒充。
- 在四份 Apache-2.0 厂商样本（`QuotesSample`、`SamplePhotoPrinter`、`TTSExample`、`quickplace`）上：未改往返结构差异为空，可写段改译，`Draft` / `Translated` / `ApprovedTranslation` / `ApprovedSignOff` 双向映射并带降级规则，锁定与 `x-sdl-comment` 批注保持只读（#802 / #803 / #804）。
- **未经 Trados Studio 实机回读。** 支持边界：[sdlxliff-support-boundary.md](sdlxliff-support-boundary.md)。Gate 2 的 SDLXLIFF 自动化记录为 29 passed。

### MQXLIFF

- 按字面 `MQXliff` 命名空间识别；在 5 份 MIT 真实导出样本与合成样本上：未改往返差异为空，可写段改译，`mq:status` / `mq:locked` 按边界映射，历史单元与白名单内 `mq:` 容器原样保留（#811 / #815 / #840）。
- **对照实验结论：对照样本不足，暂无法判定。** 缺 memoQ 导出的标准 XLIFF 对照样本，也没有 memoQ 客户端回读；详见 [mqxliff-comparison-experiment.md](mqxliff-comparison-experiment.md) 与 [memoq-support-boundary.md](memoq-support-boundary.md)。Gate 2 的 MQXLIFF 自动化记录为 32 passed。

### 术语、中文 QA 与验收

- **术语**：受控拉丁词形归并（冠词、单复数、所有格）、高频核心术语在译文开始前的保守预冻结，以及锁定术语未用首选译名且译文残留源词形时的输出侧硬拦截（INV-T5）；不覆盖人工修改段（#851，issue #794）。
- **中文文学 QA**：确定性检查重复/断开破折号、章节标题双语括号注、文学正文多余英文夹注、外层英文弯单引号；按目标语与体裁分层，避免在学术/技术/法律等文本误报（#849，issue #793）。
- TBX 术语交换继续作为正式交换格式；Trados 2026 用 `.ttb` 取代 `.sdltb` 的兼容说明已入库（#812，issue #461）。**`.ttb` / `.sdltb` 不读不写**，交换前需在工具外转成 TBX V2 或 xlsx / csv。
- Gate 1–4 的自动化验收记录与逐格式支持边界已入库（#845）；Gate 4 的剩余不变量守护由 #853 补齐，#880 修复 GUI QA 暴露的产品缺陷。[support-boundary.md](v0.9.0-acceptance/support-boundary.md) 是外部口径的唯一依据。
- **Gate 5（Windows / macOS 真机）只完成一部分，Gate 6（三类真人译员）未做。** 见下文「真机验收」；Gate 6 移到 1.0（#902）；#153 保持开放。

## 工作台、审校与交付

- **相同原文传播**：只读预览（#784）、单事务采用（#800）、工作台「应用」接入采纳事务（#894）；TM 候选刷新移出 GUI 线程并有回归用例（#892）。
- **锁定段筛选与显式解锁**：状态筛选新增「已锁定」；锁定段在「更多」中提供「解锁本段…」，确认框默认取消，解锁后显示「已解锁（原锁定）」并可随时重新锁定。XLIFF 1.2 往返、SDLXLIFF、MQXLIFF 写回只改译文、保留原锁定属性，导出提示「N 个原锁定段被修改」；生成式 XLIFF 用 `translate="no"` 保留锁定语义（#917）。
- **审校「AI 解读」**：在 0.8.6 的只读入口上，补齐关联实体、历史决策、匹配术语与当前段 TM 提示，并在完成状态行附调用次数与 Token 估算；仍严格白名单、只读、不写交付物（#818，issue #525）。
- **译文表格行级 QA 告警标记**：`⚠` 与审校队列同口径，两条刷新路径都立即生效（#813，issue #780）。
- **交付内容矩阵**：修复内容 × 格式矩阵错位，提升为常驻核心卡片并重排准备页优先级（#839，issue #836）。
- **实验性双语 EPUB**：原文段在上、译文段在下的交替流式导出，默认关闭并在交付矩阵标「实验」；保留图片、封面、书内链接与缺译占位，不替代现有纯译文 EPUB（#852，issue #760）。
- **GUI QA 缺陷**：准备页分段被保留、顶栏启动保存选项、未触碰面板不再覆盖交付格式、must-fix 计数与交付清单同源、DOCX 源稿更新只对正文段落对齐、CSV/TBX 术语导入的 BOM / 大小写 / `termStatus` 处理（#880）。

### 界面可用性

- **任务库**：文档封面与导入格对齐；小项目在空间足够时并排，保留卡片复用与按需加载；翻译进度达到 100% 时显示实际状态。
- **项目列表**：突出选中行，支持键盘切换与定位。
- **审校分栏**：统一内边距与分隔线，只提示当前可用的快捷键，并说明人工结项对译文的影响。
- **设置**：切换页面保留用户调整的窗口尺寸；模型连接按内容紧凑排列，多条时支持搜索与独立滚动，同时保留本地模型、辅助用途、思考强度与固定操作栏。

## 长文档、性能与稳定性

- **长文档画像**：按章 / 按长文自适应采样并补章节大纲回退，解决长篇书稿只覆盖开篇的问题；按章滚动的 Book Bible 留到 0.9.1（#848，issue #795）。
- **#454 热点**：打开任务不再同步建增量字数与交付预检，`hide_all` 不再重入；打开 10,000 段任务的中位耗时 652.4 → 76.4 ms（#814）。交付预检的 `script_leak` 全量扫描 139.7 → 12.4 ms、`unresolved_blocking` 20.42 → 1.84 ms、「必须处理」筛选复用缓存（#816 / #837）。
- **#442 删除**：删除后不再在 GUI 线程整库重建卡片；300 任务任务库的最长 GUI 间隙 638.2 → 82.9 ms（#808）。**Windows 真机复测未做**（离屏同路径已验）。
- **#456 交互延迟**：macOS M4 offscreen 上五项合并 p95 为 17.642 / 23.648 / 12.163 / 14.582 / 13.976 ms，均在预算内（#841 记录）；`select_segment` 在 macOS 同口径万段 S5 上中位 212.10 → 49.87 ms（#896）。
- **Windows #456**：10,000 段 `select_segment` 5 轮 p95 实测 **125 / 141 / 32 / 42.47 / 76.37 ms**，2 轮超 100 ms 预算，波动大、尚未稳定；`type_echo` / `page_switch` / `open_panel` 在预算内。`scroll` 在 W-90a 为 3.9 / 1.15 ms（不再记 0.0；此前的 0.0 是 `time.monotonic` 的约 15.6 ms 粒度，测量已改用高分辨率时钟，#928）；DPI 1.0 / 1.5 / offscreen 三组为 26 / 21 / 27 ms，相当。本版未在冻结包上复测（现有测量工具的冻结模式不支持该场景），尚无定论。
- **不变量与并发**：补齐 INV-L5 暂停重启、INV-E6 二进制等价与编辑/术语并发守护（#853）；级联删除先探测 owner 是否存活（#854）。
- **CI**：Linux 全量回归按精确分片并行（#847）；冻结包 g3 失败改为短消息、失败留全量报告并独占执行（#901）；Windows frozen rounds 的探测、驱动超时预算与按轮日志已修复（#900）。

## 更新提示

- 启动后台检查新版本并在侧栏显示可展开提示，结果按 6 小时 / 15 分钟缓存，隐私模式下静默跳过（#624，issue #518）。
- 设置中可关闭启动检查；提示可展开版本亮点与「稍后」，同版本在缓存有效期内不再提示，新版本出现后恢复（#893）。真实 Windows / macOS 客户端未验。

## 边界（本版不作为对外能力宣称）

- **CAT 互操作尚未经真实译者在 Trados / memoQ 中试用**；Gate 6 移到 1.0（#902）。不得说「支持 CAT 格式」「已通过 Trados / memoQ 验证」。
- **XLIFF 2.0** 只有合成夹具上的受限双向；无官方 XSD、无真实语料、无 CAT 回读；2.x 其他版本、`<ignorable>`、CAT 专有扩展不在范围。不得说「支持 XLIFF 2.0」。
- **SDLXLIFF / MQXLIFF** 只在公开样本集上验证，**未经 Trados Studio / memoQ 客户端回读**。
- **MQXLIFF 对照实验：对照样本不足，暂无法判定**；缺 memoQ 标准 XLIFF 对照样本与客户端回读。
- **Windows `select_segment` 5 轮中 2 轮超 100 ms 预算，波动大、尚未稳定**；#456 保持开放，本版未在冻结包上复测。macOS 数字来自 offscreen，不是原生 Cocoa 窗口测量。
- **Gate 5 未全部完成**，Windows 尤其如此；本版不把 CI/offscreen 结果当作真机验收。

## 推迟到 0.9.x

- 一批已决定推迟到 0.9.x 的改动不在本版；本版不列细节。

## 真机验收

macOS（Apple 芯片，macOS 27.0.1，冻结包）：

- `v0.8.7-rc.1`：冒烟、5 轮同进程自检通过；原生窗口检查部分通过；纯键盘流程不通过（即上面的保存问题）。万段文档的性能项在源码模式下通过，不是冻结包结果。
- `v0.8.7-rc.2`：冒烟通过；纯键盘停顿后保存 20 段、重开逐字核对通过；原生 Cocoa 自检（DOCX 全流程与 3 轮长跑）通过。原生窗口检查未在 rc.2 上重做。

Windows（真机，`v0.8.7-rc.1` 冻结包）：冒烟与 5 轮同进程自检通过。安装包安装冒烟、纯键盘流程、#456 复测未做；rc.2 未在 Windows 真机上验。

## 未验与已知问题

- Gate 5 未全部完成（见上）；Windows 安装版 / 便携版没有完整的真机验收；#153 保持开放。
- Gate 3 的专业译员真人走查未做；Gate 6 的三类真人译员试用移到 1.0（#902）。
- Windows `select_segment` 5 轮中 2 轮超 100 ms 预算，波动大、尚未稳定；未在冻结包上复测，#456 保持开放。
- 默认窗口宽度下，工作台状态筛选的「已锁定」会折到第二行（macOS 上观察到），不影响功能，后续版本修。
- macOS 上调整窗口位置后重开，横坐标可能变化（尺寸保留），原因未查明。
- 在 Folith 内由用户手动锁定的段，解锁、修改并重新锁定后，XLIFF 1.2 按计划导出仍会拒绝写回；XLIFF 1.2 往返导出不受影响。
- #442 的 Windows 真机复测未做。
- #518 的更新提示未在真实 Windows / macOS 客户端上验。
- #454 / #442 已修热点在极端数据与 Windows 真机上的表现未复测。

## 发布前核对表

| 项目 | 状态 |
| --- | --- |
| 版本号四处 | **已改 0.8.7**：`pyproject.toml`、`core.py` User-Agent、`folith/ocr_online.py` User-Agent、`tests/smoke_test.py` 断言 |
| 代码基线上的 CI | **通过**：`fa0d5b66` 的 [Release Validation](https://github.com/xueyang-dev/Folith/actions/runs/49071208808)（含两平台全量与候选包） |
| macOS arm64 DMG 原生验收 | **部分通过**（见「真机验收」） |
| Windows x64 安装版 / 便携版原生验收 | **未完成** |
| Gate 5 两平台真机记录 | **部分**；带缺口发布由维护者决定 |
| Gate 6 真人译员试用 | **移至 1.0**（#902），不作为 0.8.7 发布阻断 |
| 支持边界 | 按 [support-boundary.md](v0.9.0-acceptance/support-boundary.md) 写 |
| 未纳入本版 | 一批 0.9.x 改动推迟 |

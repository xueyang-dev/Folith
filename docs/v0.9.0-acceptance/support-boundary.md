# 支持边界声明（v0.8.7 / #153，基线 `ba6055e0`；XLIFF 2.0 一节按 2026-12-12 Q-2 实跑更新，基线 `f7243c91`）

这是给外部口径用的边界，不是能力宣传。0.9.0 在维护者确认并把 README / 发行说明逐句改齐之前，不得超出下表。本文件不修改那些对外文档。

事实来源只有两类，写在每一节里：

1. **本单实跑**：Gates 1–4 的 pytest，数字见同目录其他文件。darwin + `QT_QPA_PLATFORM=offscreen`。
2. **本基线已有代码与文档**，本单**没有**重跑对应套件。这种句子一律标成「未在本单重测」，不能当成新的通过数。

**Trados Studio 与 memoQ 桌面客户端的实机回读，本单全部未做。** 下面每一种格式都因此不能写「已通过 Trados 验证」或「已通过 memoQ 验证」。Gate 6 的三类译员试验未做。Gate 5 的真实 Windows / macOS 原生客户端未做。

## 总表

| 格式 | 版本 / 识别 | 本基线允许的操作 | 显式拒绝或不承诺 | 本单实跑 | Trados / memoQ 实机 |
| --- | --- | --- | --- | --- | --- |
| XLIFF 1.2 | OASIS `urn:oasis:names:tc:xliff:document:1.2`，version `1.*` | 导入、编辑可写段、按外部 id 写回译文、不写译文时原字节导出、重开保留编辑、锁定段只读 | 锁定段写回、伪造外部 id、无法证明安全的结构；扩展名不能冒充方言 | Gate 2：68 passed / 0 skipped | 未回读 |
| XLIFF 2.0 | OASIS `...:2.0`，version 字面 `2.0` | 合成夹具上的受限双向：导入、编辑可写 segment、写回 target 与 `segment@state`、不写译文时原字节导出、重开保留身份；多 `<file>`、多 `segment`、inline、`notes` | 未映射 `state` / `subState`、未知容器命名空间、缺 `id` / `srcLang` / `trgLang`（无显式目标语言时） / `<source>`、损坏 XML、target 含注释时的编辑；无官方 2.0 XSD；2.x 其他版本 | Gate 2：34 passed / 0 skipped | **未在 Trados / memoQ 回读** |
| SDLXLIFF | XLIFF 1.2 + `sdl` 命名空间 `http://sdl.com/FileTypes/SdlXliff/1.0`，`sdl:version="1.0"` | 样本集上的受限双向：未改 diff 为 0；可写段改译；锁定与批注保持；界面写回字节等于内核 | 无命名空间、`sdl:version` 不是 1.0、未知 `sdl:` 节点、`Rejected*` / 未知 `@conf`、悬空批注 id、SDLPPX/SDLRPX、项目包 | Gate 2：29 passed / 0 skipped；P3-6 界面用例另计在 MQ 文件的 10 条里 | **未在 Trados Studio 回读** |
| MQXLIFF | XLIFF 1.2 + 命名空间字面量 `MQXliff` | 样本集上的受限双向：未改 diff 为 0；可写段改译；`mq:locked="locked"` 只读；界面写回字节等于内核 | 仅扩展名或注释里的字样、未知 `mq:`、Reviewer2/3 等未采样状态、MQOUT/MQBACK、memoQ Server、split/join、`.mqxlz` | Gate 2：32 passed / 0 skipped | **未在 memoQ 回读** |
| TMX | 导入用例与导出器均为 **1.4** 风格（`build_tmx` 写 `version="1.4"`） | 按语言对规则导入可入库单元；导出审校合格段为 `memory.tmx`；冲突不覆盖已审记忆 | 可证明的语言不符不改标签硬入库；行内无法处理的单元跳过；头、`prop`、`note`、额外语言记入损失。不是任意 TMX 无损往返 | Gate 1 报告与导入检索通过。导出器未另跑套件 | 未回读 |
| TBX V2 | `termEntry` / `langSet`；导出 `martif type="TBX"`（代码注释：TBX 2.0 风格） | 导入前两种语言的首个 term；交付 `terms.tbx`；损失记入报告 | 同语言多个 term、第三语言、`termNote` / `descrip` 等不进核心模型 | Gate 1 的 TBX 计数与损失断言在 36 passed 内 | 未回读 |
| TBX V3 | `conceptEntry` / `langSec` | **无导入** | 现有解析认不出 `langSet` 即失败。本单没有 V3 夹具测试 | 未测（无用例） | 未回读 |
| `.ttb` / `.sdltb` | Trados Studio 2026 本地术语库 / 旧 MultiTerm | **不读不写** | 不承诺以后支持。交换要先变成 TBX V2 或 xlsx/csv。见 #461 文档 | 未测（无用例） | 未回读 |
| DOCX | OOXML `.docx` 源；纯译文重建、双语重建、以及仅 DOCX 源的原包写回（Contract v1 文档如此声称） | 见下文。纯译文/双语不得叫成原格式保真 | 非 DOCX 源不做原包写回；未决修订按契约文档应拒绝。INV-E6 内容等价仍缺 | **本单未重跑** `tests/docx_contract_v1_test.py` | 未回读；本单也未用 Word / LibreOffice 打开 |
| EPUB | 源后缀 `.epub`；交付为流式译文 EPUB（`translation.epub`）与实验性双语交替 EPUB（`bilingual.epub`，EPUB 3 导航 + NCX） | 勾选「译文电子书」导出流式译文 EPUB；另可显式开启实验性「双语对照 · EPUB」开关导出 `bilingual.epub`（默认关闭、不进任何默认预设） | **不写回原 EPUB**。双语 EPUB 为实验功能，默认关闭且尚未经实机阅读器验收。图中文字不翻译。有 DRM 的书不在「无 DRM 正文」说明之内 | **本单未重跑** `tests/epub_export_test.py` | 未回读；本单也未用阅读器打开 |
| PDF | 源后缀 `.pdf`；纯译文 PDF；仅 PDF 源的原版式 PDF（`folith/pdfrender`，`RENDERER_VERSION = 5`） | 文本层任务可走翻译与原版式重建选项 | 无双语 PDF。非 PDF 源不提供原版式。扫描件不是原版式保真。INV-E6 仍缺。字号下限在代码里是 7.0 pt、相对源字号 0.62，**本单未重跑渲染测试，不把这两个常数说成重新验收过** | **本单未重跑** PDF 渲染套件 | 未回读；本单也未用 PDF 阅读器打开 |

## XLIFF 1.2

允许：把 `<trans-unit>` 收成任务行（roundtrip 路径沿用历史策略：空/纯空白/纯 inline 源文单元不建任务行，旧任务仍可导出；2.0 才要求每个 segment 一行）；`translate="no"` 排除；`locked` 进入只读行并拒绝写回；未改导出保持原字节；改译只替换允许的目标文本；任务内重开保留人工译文；从任务新写的 1.2 走 `xliff_writer` 的架构校验（17 passed）。

拒绝：锁定段覆盖、外部 id 对不上、仅靠 `.xlf` 以外的方言扩展名开启写回。Gate 2 的假 SDL/MQ 扩展名用例已通过。

未验证：真实译员文件在 Trados / memoQ / 其他 CAT 里打开这份写回结果。XSD 通过条件是「不新增错误」，不是「每一份原文件都是 strict 合法」。

## XLIFF 2.0

允许（仅合成夹具，Slice Q-2）：识别根命名空间 `urn:oasis:names:tc:xliff:document:2.0` 且 `version` 为字面 `2.0` 的文件；按 `<file>@id` + `<unit>@id` + `segment@id` 建立任务行（多 file、单 unit 多 segment；空源文、纯空白、纯 inline 的 segment 也各占一行）；`translate="no"` 从 file/group/unit/segment 继承为只读；`source` / `target` 的 `ph` / `cp` / `pc` / `sc`+`ec` / `sm`+`em` 与未知命名空间内联负载用编号占位符；file/unit/segment `notes`、`skeleton`、`originalData` 原样保留；未改导出在公开入口返回原字节；核心写回的 no-op 结构 diff 为空；改译后只允许 target 子树与 `segment@state` 的白名单差异；同一源字节重导入身份稳定。

拒绝：`<file>` 缺 `id` 或 id 重复；根缺 `srcLang`、根缺 `trgLang` 且调用方未指定目标语言、或 `<xliff>`/`<file>` 的语言互相矛盾；`<ignorable>`；未知容器命名空间；`segment@state` 不在 `initial` / `translated` / `reviewed` / `final`；编辑带 `subState` 或其他未映射状态属性的 segment；`ec` / `em` 的 `startRef` 找不到开始标记；损坏 XML；`version` 不是字面 `2.0` 的 2.x 文件；target 含 XML 注释/处理指令时的编辑（未改往返仍保留）。拒绝消息带原因与行号，失败发生在写目标文件之前。

未验证：**仓库没有 OASIS XLIFF 2.0 XSD，本切片没有下载，也没有官方 schema 校验。** 独立校验只有 XML 解析（禁 DTD / 实体 / 网络）、确定性结构 diff、Tag QA 与夹具上的拒绝断言。**没有 Trados Studio / memoQ / 其他 CAT 工具回读，也没有真实 2.0 语料；没有 macOS/Windows 原生窗口实机验收。** 2.0 的 CAT 专有扩展、`<ignorable>`、2.x 其他版本仍未纳入。

不得对用户说「完美支持 XLIFF 2.0」；对外口径只能是「合成夹具上验证的受限双向兼容，未经 Trados/memoQ 回读」。

## SDLXLIFF

允许（样本集，Slice A–C）：按命名空间识别；未修改往返结构 diff 为空；可写段改译并做白名单结构校验；`Draft` / `Translated` / `ApprovedTranslation` / `ApprovedSignOff` 的映射与降级规则以 [docs/sdlxliff-support-boundary.md](../sdlxliff-support-boundary.md) 为准；锁定与 `x-sdl-comment` 保持只读；offscreen 界面在已验证文件上显示「经样本集验证的受限双向兼容，未经 Trados Studio 验证」，且未改导出字节相同，改译导出字节等于内核。

拒绝：没有 `sdl` 命名空间；`sdl:version` 不是 `"1.0"`；Gate A 白名单之外的 `sdl:` 节点；`RejectedTranslation` / `RejectedSignOff` / `RejectedInternal` 与未知 `@conf`；悬空 `@sdl:cid`；带不能同步的 XLIFF 状态属性时整次写回拒绝。SDLPPX、SDLRPX、`.sdlproj` 不在范围内。

未验证：Trados Studio 2021/2022/2024 或任何版本的实机重新打开。自动化绿不等于该句可以删掉。

## MQXLIFF

允许（样本集，Slice A–C）：只认真实 `MQXliff` 声明；未修改往返 diff 为空；可写段改译；`mq:status` 的降级与保留规则以 [docs/memoq-support-boundary.md](../memoq-support-boundary.md) 为准；`mq:locked="locked"` 与伴随的 `translate="no"` 只读；历史单元与白名单内的 `mq:` 容器原样保留；offscreen 界面文案含「未经 memoQ 实机验证」。

拒绝：扩展名或注释伪造；白名单外 `mq:`；`Reviewer2Confirmed` / `Reviewer3Confirmed` 及其他未见过的 `mq:status`；不能安全同步的 `approved` / `target/@state` / `state-qualifier`。不读写 MQOUT、MQBACK、memoQ Server、在线项目、split/join 之后的文档、`.mqxlz`。

未验证：任何版本的 memoQ 桌面客户端重新导入。兼容矩阵 §5 的对照实验仍是缺口。Gate 6 第三类（memoQ 双语交换）未做。

## TMX

允许：TMX 1.4 风格文件经 `import_tmx` 入库。与调用方目标语言可证明相同（含 `zh` 与 `zh-CN` 都落到简体中文、`en` 与 `en-US` 这种纯宽窄标签）则导入。可证明不同（简体中文任务上的 `zh-TW`，或主语言不同）则拒绝该单元，不改标签冒充。无法证明（`zh-Hans`）则按调用方语言导入并警告。冲突不覆盖已审记忆。导出 `memory.tmx` 只含合格审校段，根属性 `version="1.4"`（`folith/assets.py` 的 `build_tmx`；本单未另跑导出测试）。

拒绝 / 损失：缺语言对、不合格、无法处理的行内内容、额外语言、TU/TUV 属性、`prop`、`note`、文件头。这些在 `metadata_rich.tmx` 上有精确计数（Gate 1）。零导入是错误，不是空成功。

未验证：Trados 记忆库或 memoQ TM 的实机导入导出。未宣称 TMX 1.1/1.3 或其他版本。

## TBX V2、TBX V3、`.ttb`

V2 / TBX-Basic（`termEntry` / `langSet`）允许导入。每个条目只取前两种语言的第一个 `term`。`metadata_rich.tbx` 上本轮断言：5 条里导入 2，语言未知 1，语言不符 1，缺对 1；`termNote`、额外语言、同语言多词、`descrip`、条目元数据、根元数据进入损失清单。交付文件名 `terms.tbx`，根为 `martif type="TBX"`。

V3 不导入。依据是 `parse_termbase_tbx` 与 [docs/tbx-trados-ttb-compatibility.md](../tbx-trados-ttb-compatibility.md)。**本单没有 TBX V3 测试**，所以这是代码与既有文档边界，不是一条新的红灯用例。

`.ttb` 与 `.sdltb` 不读不写，也不承诺将来直接支持（#461）。术语交换后缀是 `TERMBASE_SUFFIXES = (".xlsx", ".csv", ".tbx", ".tmx")`，因此 `.xls` 不在导入白名单。CSV/XLSX 的报告形状测试含在 Gate 1 的 36 passed 里，但它们不是 `.ttb`。

从 Trados 2026 `.ttb` 到 Folith 必须在工具外先变成 TBX V2 或 xlsx/csv。本单没有做这次转换，也没有在 Studio 里导出过 MTF。

未验证：MultiTerm、Trados 术语视图、memoQ 术语库的实机往返。

## DOCX

源后缀含 `.docx`（`SOURCE_SUFFIXES` 为 `.pdf`、`.docx`、`.epub`、`.txt`、`.md`、`.markdown`）。

允许，且必须分开说：

- 纯译文 DOCX（`deliver_plain_docx`）和双语 DOCX（`deliver_bilingual_docx`）是重建文档，不是原包保真。
- 标记术语与难点只在双语 DOCX（`enable_annotate`）。
- 原格式 DOCX（`deliver_original_docx`）只对 DOCX 源提供。`docs/docx-contract-v1.md` 写明 2026-10-26 垂直切片已完成，测试在 `tests/docx_contract_v1_test.py`。**本单没有跑该文件**，因此这里不报通过数。#153 正文仍把 #26 列为原包保真场景的外部前提；本单不裁决该 issue 的开关状态，也不用「契约文档说完成了」代替这次验收。

拒绝 / 不承诺（契约文档原文，未在本单重测）：未决修订应在翻译前拒绝；文本框、批注、公式、图片保留且未翻译部分必须可见；不得用整份重建冒充 surgical round-trip；不承诺与原文逐页相同。非 DOCX 任务的界面原因是「仅 DOCX 任务可用」。

INV-E6 仍缺：重建 DOCX 的内容等价没有直接不变量测试。

未验证：本单没有用 Word 或 LibreOffice 打开产物，没有在 Trados / memoQ 里打开。

## EPUB

允许：PDF / DOCX / EPUB / TXT / Markdown 任务按交付开关导出流式译文 EPUB（`deliver_epub` → `translation.epub`），以及实验性双语交替 EPUB（`deliver_bilingual_epub` → `bilingual.epub`，每段原文在上、译文在下，默认关闭、不进任何默认预设）。仓库说明见 [docs/epub-export.md](../epub-export.md)（EPUB 3 导航与 NCX、双语排版规则、图片与缺译规则）。**本单未重跑 `tests/epub_export_test.py`，不引用该文档里的历史通过数当作本次结果。**

拒绝：不写回原 EPUB（界面原因：「暂不支持写回 EPUB 原格式；可导出纯译文 EPUB。」）。双语 EPUB 属于实验功能且尚未经实机阅读器验收。不翻译图内文字。不承诺页码、坐标、字体与原分页。纯扫描或来源映射不可靠时，既有说明是停止导出而不是猜位置——该行为未在本单重测。

未验证：本单没有用 Apple Books、微信读书或手机端打开。没有 Trados / memoQ 回读（EPUB 也不是这两种工具的双语交换格式）。

## PDF

允许：导入 `.pdf`；纯译文 PDF（`deliver_pdf`）；仅当源是 PDF 时提供原版式译文 PDF（`deliver_original_pdf`，`original_layout_pdf_applicable`）。渲染器代码的 `RENDERER_VERSION` 为 5。

拒绝：双语 PDF（界面原因：「双语 PDF 暂无导出能力。」）。非 PDF 源不提供原版式。原版式不是「字节级等于原 PDF」。扫描页、矢量图、图注是否进入译文，以既有导出说明为准，本单未重测。INV-E6 仍缺，PDF trailer ID 被点名为不可直接比字节的原因之一。

未验证：本单没有跑原版式渲染测试，没有用阅读器打开，没有在 Trados / memoQ 中回读。

## 本边界明确不授权的发布句

- 「支持 CAT 格式」或「支持 XLIFF」（不指出版本与方言）。
- 「支持 XLIFF 2.0」。
- 「已通过 Trados Studio 验证」或「已通过 memoQ 验证」。
- 「TMX/TBX 无损迁移」或「支持 Trados 2026 `.ttb`」。
- 「DOCX/EPUB/PDF 原格式保真已在 #153 本轮验收」。
- 「Gate 5 / Gate 6 已完成」或「#153 可以关闭」。

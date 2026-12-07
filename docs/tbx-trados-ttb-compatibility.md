# TBX 与 Trados Studio 2026 `.ttb` 兼容说明

> 关联 Issue：`#461`  
> 目标范围：说明 Trados Studio 2026 将本地术语库改为 `.ttb` 后对 Folith 用户的影响；明确 Folith **不读写 `.ttb` 与 `.sdltb` 且不承诺未来支持 `.ttb`**，对外术语交换边界仍为 **TBX**（以及 `.xlsx` / `.csv`）。下述涉及外部软件界面的表述均标注对应文档版本或公开实测出处；如实际菜单随版本调整，请以您使用的 Trados Studio 2026 界面为准。

---

## 1. Trados Studio 2026 的格式与架构变化

- **64 位（x64）架构**：Trados Studio 2026 Release 以原生 64 位（x64）版本发布（见 [RWS 开发者文档：Update Plugins to Trados Studio 2026 Release（Transition to 64-Bit）](https://developers.rws.com/studio-api-docs-beta/articles/hints_tips/Update_Plugins/how_to_update_plugins_to_trados_studio.html) 与 [Trados 官方博客说明](https://www.trados.com/blog/what-to-expect-in-the-faster-smarter-upcoming-Trados-Studio-2026-Release/)）。
- **本地文件型术语库改为 `.ttb`**：在 Trados Studio 2026 Release（API 文档版本 `19.0.0.3043`）中，本地基于文件的术语库使用 `.ttb` 扩展名（见 [RWS 开发者文档：Introduction to File-based Termbases](https://developers.rws.com/studio-api-docs-beta/apiconcepts/terminology/file_based_termbase_introduction.html) 与 [Creating a File-based Termbase](https://developers.rws.com/studio-api-docs-beta/apiconcepts/terminology/creating_a_file_based_termbase.html)），替代原本的 `.sdltb`。
- **Studio 2026 与 MultiTerm 2026 的本地格式隔离**：根据 `TradosStudio2026Release_19.0.0.3043` 与 `MultiTermDesktop2026Release_19.0.0.280` 的公开实测，Trados Studio 2026 本地仅处理 `.ttb` 而不支持直接启用旧版 `.sdltb`，旧版 `.sdltb` 需先在 Studio 2026 中迁移为 `.ttb`；同时 MultiTerm 2026 Desktop 仍处理 `.sdltb` 与 XML，不支持 `.ttb`（见 [STUDIO A-COLOR 实测说明](https://note.com/studioacolor/n/n0bf8873a784d?hl=en) 与 [RWS 社区产品讨论](https://uat.community.rws.com/ideas/trados-portfolio-ideas/i/trados-studio/termbase-editing-in-new-termbase-view-file-support-for-sdltb-in-trados-studio-2026-file-support-for-ttb-in-multiterm-2026)）。
- **原生导出格式为 MultiTerm XML（MTF），而非 TBX**：在 `19.0.0.3043` 的公开操作实测中，Trados Studio 2026 从 `.ttb` 执行术语导出（Export）生成的是 **MultiTerm XML（MTF，`.xml`）** 文件，术语库结构定义可另外导出为 `.xdt` 文件（见 [STUDIO A-COLOR 导出实测](https://note.com/studioacolor/n/n172f17ce3288?hl=en)）；同期 [RWS 社区产品讨论](https://uat.community.rws.com/ideas/trados-portfolio-ideas/i/trados-studio/termbase-editing-in-new-termbase-view-file-support-for-sdltb-in-trados-studio-2026-file-support-for-ttb-in-multiterm-2026) 也反映用户端导出选项仅见 MTF，并请求后续增加 TBX / XLSX 支持。目前没有官方依据表明 Studio 2026 本地 Termbases 视图可直接导出或直接导入 TBX / XLSX / CSV。

---

## 2. Folith 的能力边界（重要声明）

- **不读写 `.ttb` / `.sdltb`**：Folith 当前既不读取也不写入 `.ttb` 与 `.sdltb` 文件，也**不承诺**在后续版本中直接支持读写 `.ttb`（或 `.sdltb`）。
- **以 TBX V2 与指定表格格式为交换边界**：Folith 与外部 CAT 工具之间的术语交换接口为 **TBX V2（或 TBX-Basic / ISO 30042:2008 结构）**，以及 `.xlsx`、`.csv`；**TBX V3 与 `.xls` 目前不支持导入**。在仓库当前实现中：
  - 译前术语库导入后缀白名单定义为 `TERMBASE_SUFFIXES = (".xlsx", ".csv", ".tbx", ".tmx")`，入口为 `attach_termbase`（见 [`folith/qt/adapter.py`](../folith/qt/adapter.py)），因此仅支持现代 Excel `.xlsx` 而不接受 `.xls`。
  - TBX 解析函数 `parse_termbase_tbx` 仅解析 `termEntry` / `langSet` 节点（TBX V2 与 TBX-Basic / ISO 30042:2008 结构），按每个 `termEntry` 取前两种语言的首个 `term`（见 [`folith/engine/glossary_checks.py`](../folith/engine/glossary_checks.py)）；采用 `conceptEntry` / `langSec` 结构的 **TBX V3** 文件无法被识别，导入时会报缺少 `langSet`（见 [`folith/engine/glossary_checks.py`](../folith/engine/glossary_checks.py) 及 [TBX-Basic 结构说明](https://www.tbxinfo.net/ns/dct/basic)）。
  - 交付资产导出生成 TBX 2.0 风格 XML（`<martif type="TBX">`）文件 `terms.tbx`，由 `build_tbx` 与 `validate_tbx` 负责生成和结构校验（见 [`folith/assets.py`](../folith/assets.py)）。

---

## 3. 与 Trados Studio 2026 生态的术语交换路径

### 3.1 从 Trados Studio 2026（`.ttb`）导入 Folith

由于 Trados Studio 2026 原生导出为 MultiTerm XML（MTF），而 Folith 仅接受 **TBX V2（或 TBX-Basic / ISO 30042:2008 结构）** / `.xlsx` / `.csv`（**V3 与 `.xls` 目前不支持导入**），需要一次**中间格式转换**：

1. **在 Trados Studio 2026 导出 MTF XML**：在 Studio 2026（实测版本 `19.0.0.3043`）打开 `.ttb` 术语库并执行 Export，导出 MultiTerm XML（MTF，`.xml`）；如需保留完整的术语库字段定义，可在设置中一并导出 `.xdt` 定义文件（见 [STUDIO A-COLOR 导出实测](https://note.com/studioacolor/n/n172f17ce3288?hl=en)）。
2. **将 MultiTerm XML 转为 TBX V2 或 `.xlsx` / `.csv`**：可使用独立转换工具（如 **Glossary Converter**）把导出的 `.xdt` + `.mtf.xml`（或单独 `.mtf.xml`）转换为 **TBX V2（或 TBX-Basic / ISO 30042:2008 结构）**，或转为 **`.xlsx`** / **`.csv`**（见 [Glossary Converter：MultiTerm xdt/xml files](https://cerebus.de/glossaryconverter/help/MultiTermxdtxmlfiles.html)、[Formats](https://cerebus.de/glossaryconverter/help/Formats.html) 与 [TBX V2](https://cerebus.de/glossaryconverter/help/TBXV2.html)；另见 [STUDIO A-COLOR 实测中使用 Glossary Converter 转 Excel](https://note.com/studioacolor/n/n172f17ce3288?hl=en)）。
   - 注意：**TBX V3（`conceptEntry/langSec`）与 `.xls` 目前不支持导入 Folith**（见 [`folith/engine/glossary_checks.py`](../folith/engine/glossary_checks.py)、[`folith/qt/adapter.py`](../folith/qt/adapter.py) 与 [TBX V3 说明](https://www.cerebus.de/glossaryconverter/help/TBXV3.html)），因此输出格式请勿选择 TBX V3 或 `.xls`。
   - 注意：Glossary Converter 文档明确说明，若只有单独的 `.mtf.xml` 而无配套 `.xdt`，转换速度会变慢、可能遗漏未出现在导出条目中的字段定义，且需要手动指定字段类型（见 [MultiTerm xdt/xml files](https://cerebus.de/glossaryconverter/help/MultiTermxdtxmlfiles.html)）。
3. **导入 Folith**：将转换生成的 **TBX V2** `.tbx`（或 `.xlsx` / `.csv`）在任务开始前导入 Folith 术语库（见 [`folith/qt/adapter.py`](../folith/qt/adapter.py)）。

### 3.2 从历史 `.sdltb` 导入 Folith

- 如手头仍保留 `.sdltb` 原文件：可直接通过 Glossary Converter 将 `.sdltb` 转为 **TBX V2（或 TBX-Basic / ISO 30042:2008 结构）**，或 **`.xlsx`** / **`.csv`** 后再导入 Folith（见 [Glossary Converter：Formats](https://cerebus.de/glossaryconverter/help/Formats.html) 与 [TBX V2](https://cerebus.de/glossaryconverter/help/TBXV2.html)；注意 **V3 与 `.xls` 目前不支持导入**）。
- 如仅存已迁移的 `.ttb`：按上文 **3.1 节** 经由 MultiTerm XML 中转处理。

### 3.3 从 Folith（`terms.tbx`）交付到 Trados Studio 2026

1. 在 Folith 导出交付资产中的 `terms.tbx`（由 `build_tbx` 生成并通过 `validate_tbx` 校验，见 [`folith/assets.py`](../folith/assets.py)）。
2. 请先按您安装的 Trados Studio 2026 / MultiTerm 2026 具体版本核对实际导入支持：若目标版本界面不直接支持导入 `.tbx`，可通过 Glossary Converter 将 `terms.tbx` 转换为 `.sdltb` 或 MultiTerm `.xdt` + `.mtf.xml`（见 [Glossary Converter：TBX V2](https://cerebus.de/glossaryconverter/help/TBXV2.html) 与 [MultiTerm xdt/xml files](https://cerebus.de/glossaryconverter/help/MultiTermxdtxmlfiles.html)），再交由 MultiTerm 或按需迁移进 Studio 2026 `.ttb`（参见 [STUDIO A-COLOR 实测说明](https://note.com/studioacolor/n/n0bf8873a784d?hl=en)）。

---

## 4. 跨工具转换注意事项

- **层级与 ID 映射差异**：Glossary Converter 文档指出，TBX 与 MultiTerm 的字段层级模型不同，TBX V2 支持任意字符串作为 `entry Id` 而 MultiTerm 要求数字 ID，复杂多层结构在工具间转换时未必能 1:1 无损往返（见 [Glossary Converter：TBX V2](https://cerebus.de/glossaryconverter/help/TBXV2.html)）；而 TBX V3 使用 `conceptEntry/langSec` 等新结构与预定义字段规则（见 [TBX-Basic 结构说明](https://www.tbxinfo.net/ns/dct/basic) 与 [Glossary Converter：TBX V3](https://www.cerebus.de/glossaryconverter/help/TBXV3.html)），目前无法直接导入 Folith。
- **Folith 导入裁剪说明**：Folith 在导入 TBX（`parse_termbase_tbx`）时仅入库前两种语言的首个词条，并对 `termNote`、`descrip`、多语言与同语言多词条等超出核心模型的元数据做记录或裁剪，细节见 [`docs/tm-tb-migration-report-0.8.2.md`](tm-tb-migration-report-0.8.2.md) 与 [`folith/engine/glossary_checks.py`](../folith/engine/glossary_checks.py)。
- 执行跨格式批量转换前，建议保留原始 `.ttb` / `.sdltb` 备份并抽检多义词条、禁用词状态与自定义字段。

---

## 5. 参考来源汇总

- 厂商文档（64 位架构与 `.ttb` 格式）：
  - [RWS 开发者文档：Update Plugins to Trados Studio 2026 Release（Transition to 64-Bit x64）](https://developers.rws.com/studio-api-docs-beta/articles/hints_tips/Update_Plugins/how_to_update_plugins_to_trados_studio.html)
  - [RWS 开发者文档：Introduction to File-based Termbases（`.ttb`，API 19.0.0.3043）](https://developers.rws.com/studio-api-docs-beta/apiconcepts/terminology/file_based_termbase_introduction.html)
  - [RWS 开发者文档：Creating a File-based Termbase](https://developers.rws.com/studio-api-docs-beta/apiconcepts/terminology/creating_a_file_based_termbase.html)
  - [Trados 官方博客：What to expect in the faster, smarter Trados Studio 2026 Release](https://www.trados.com/blog/what-to-expect-in-the-faster-smarter-upcoming-Trados-Studio-2026-Release/)
- 版本化公开实测与社区讨论（`19.0.0.3043` / `19.0.0.280`）：
  - [STUDIO A-COLOR：How to revert Trados 2026 .ttb to .sdltb（导出 MultiTerm XML MTF / `.xdt` 实测）](https://note.com/studioacolor/n/n172f17ce3288?hl=en)
  - [STUDIO A-COLOR：Common Stumbling Blocks in Trados 2026（`.ttb` / `.sdltb` 格式隔离与菜单实测）](https://note.com/studioacolor/n/n0bf8873a784d?hl=en)
  - [RWS 社区产品讨论：Termbase editing in new termbase view / `.sdltb` / `.ttb`](https://uat.community.rws.com/ideas/trados-portfolio-ideas/i/trados-studio/termbase-editing-in-new-termbase-view-file-support-for-sdltb-in-trados-studio-2026-file-support-for-ttb-in-multiterm-2026)
- 中间转换工具文档（MultiTerm XML ↔ TBX / Excel）：
  - [Glossary Converter 官方帮助：MultiTerm xdt/xml files](https://cerebus.de/glossaryconverter/help/MultiTermxdtxmlfiles.html)
  - [Glossary Converter 官方帮助：Formats](https://cerebus.de/glossaryconverter/help/Formats.html)
  - [Glossary Converter 官方帮助：TBX V2](https://cerebus.de/glossaryconverter/help/TBXV2.html)
  - [Glossary Converter 官方帮助：TBX V3（Folith 暂不支持 V3 导入，仅供对照差异）](https://www.cerebus.de/glossaryconverter/help/TBXV3.html)
  - [TBXinfo：TBX-Basic 命名空间页（当前 V3 `conceptEntry/langSec/termSec` 结构，仅供与 V2 对照）](https://www.tbxinfo.net/ns/dct/basic)
- Folith 仓库内实现与迁移说明：
  - [`folith/qt/adapter.py`](../folith/qt/adapter.py)（`TERMBASE_SUFFIXES`、`attach_termbase`）
  - [`folith/engine/glossary_checks.py`](../folith/engine/glossary_checks.py)（`parse_termbase_tbx`）
  - [`folith/assets.py`](../folith/assets.py)（`build_tbx`、`validate_tbx`、`"terms.tbx"`）
  - [`docs/tm-tb-migration-report-0.8.2.md`](tm-tb-migration-report-0.8.2.md)

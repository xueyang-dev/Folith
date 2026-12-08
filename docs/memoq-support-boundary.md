# memoQ 支持边界声明

Issue: #146 · 里程碑: v0.8.7 · 配套兼容矩阵: [docs/mqxliff-gate-a-compatibility-matrix.md](mqxliff-gate-a-compatibility-matrix.md)

按 #146 验收标准，本文单独声明 Folith 对 memoQ 交换场景的支持边界，不与 XLIFF / SDLXLIFF 的支持表述合并。

## 支持口径声明

**Folith 对 MQXLIFF 的当前 v0.8.7 状态是：经合成样本集验证的受限双向兼容（Slice A + Slice B），未经 memoQ 桌面客户端实机回读验证。**

Slice A 与 Slice B 已在仓库内的合成 MQXLIFF 样本，以及五份已入库的 MIT 真实导出样本（`document.mqxliff`、`locked.mqxliff`、`mt.mqxliff`、`pe.mqxliff`、`translation_status.mqxliff`）上通过导入、未修改段零结构差异导出、已修改段白名单结构校验及导出后重导入一致性的自动化门禁。这些门禁**不是** memoQ 桌面客户端重新导入。在获得真实 memoQ 客户端回读证据之前，任何版本均不得宣称「已通过 memoQ 验证」或「完整支持 memoQ」。

## 当前支持范围（Slice A–C）

- **真实 `MQXliff` 命名空间声明识别**：只认根 `<xliff>` 或顶层 `<file>` 上声明的 XML 命名空间 URI 字面量 `MQXliff`（不是 URL，也不能把该扩展命名空间当成 XLIFF 根命名空间）。仅有 `.mqxliff` 扩展名、在 `<note>` 或其它文本中携带 `MQXliff` 字样，或对并未声明该命名空间的 XML 显式传入 `roundtrip=True`，一律保持只读、仅原字节导出。任务上的 `roundtrip=True` 只有在这次真实命名空间判定通过后才会写下；界面上的可写回提示与「`roundtrip=True` 且源文件仍声明真实 `MQXliff`」一致，缺旗标、非真命名空间或含扩展被拒的任务都不显示可写回。
- **P 类原样保留**：Gate A 白名单内的 memoQ 元数据与容器原样保全，不因改译而改写。包括 `mq:docinformation`（及其子树）、`mq:export-path`、`mq:commitinfos`、`mq:minorversions` / `mq:historical-unit`、`mq:insertedmatch`、`mq:comments`、`mq:startingws` / `mq:endingws`、`mq:originalsource`、`mq:nosplitjoins`、`mq:warnings40`。历史快照保持原样；标准 `<note>` 与 `mq:comments` 成对保留，不只留其中一份。
- **改译段 `mq:status` 降级**：未重新审校的改译把已有 `mq:status` 降为 `PartiallyEdited`（译文非空）或 `NotStarted`（清空），并去掉过期的 `mq:segmentproofread`。原文件省略 `mq:status` 的单元，改译后仍省略。未改动的 `MachineTranslated` / `PreTranslated` / `ManuallyConfirmed` / `Reviewer1Confirmed` / `Proofread` 保持原值；`Reviewer1Confirmed` 与 `Proofread` 在未改动或按审校提升写回时不降级。
- **锁定段只读**：`mq:locked="locked"`（值等于本地名，不是 `"true"`）以及伴随的 `translate="no"` 保持只读，导出绝不覆盖锁定段译文。
- **含 R 类 / 混用未证明状态显式拒绝写回**：白名单之外的 `mq:` 节点、未采样状态（含 `Reviewer2Confirmed` / `Reviewer3Confirmed` 及其它未知 `mq:status`）在导入或写回前显式拒绝。单元上另有 Folith 不能安全同步的状态属性（如 `trans-unit/@approved`、`target/@state`、`state-qualifier`、外来 `status`）时，公开接口与任务导出都在生成输出前拒绝写回，绝不导出失效状态。

## 明确不承诺的范围

- **未经 memoQ 实机回读验证**：自动化样本门禁不能代替 memoQ 桌面客户端重新导入。
- **MQOUT / MQBACK**：不读写 memoQ 项目包。
- **memoQ Server**：ProjectServer、Web Service API、在线项目与同步工作流均不支持。
- **split/join**：样本未覆盖实际拆分或合并之后的文档，不得声明支持。
- **Reviewer2 / Reviewer3**：无样本；遇到即拒绝，不猜测映射。
- **`.mqxlz`**：项目内压缩包不在本声明范围内；当前入口仅限单文件 `.mqxliff`。

# SDLXLIFF 支持边界声明

Issue: #145 · 里程碑: v0.8.7 · 配套兼容矩阵: [docs/sdlxliff-gate-a-compatibility-matrix.md](sdlxliff-gate-a-compatibility-matrix.md)

## 支持口径声明

**Folith 对 SDLXLIFF 提供「经样本集验证的受限双向兼容，未经 Trados Studio 验证」。**

本实现已在 `QuotesSample.docx.sdlxliff`、`SamplePhotoPrinter.doc.sdlxliff`、`TTSExample.docx.sdlxliff` 和 `quickplace.docx.sdlxliff`（Apache-2.0 真实厂商样本集）上通过导入、未修改段零结构差异导出、已修改段白名单结构校验及导出后重导入一致性的 Gate B 门禁验证，**但尚未在 SDL Trados Studio桌面客户端中实机回读验证**。

## 当前支持范围（Slice A–C）

- **格式识别与拒绝保护**：严格依据根 `<xliff>` 或 `<file>` 上的 XML 命名空间声明（`http://sdl.com/FileTypes/SdlXliff/1.0`）与 `sdl:version="1.0"` 识别 SDLXLIFF；仅靠 `.sdlxliff` 扩展名、在 `<note>` 文本中携带命名空间字符串或对非 SDL XML 显式传入 `roundtrip=True` 的文件一律保持只读、仅原字节导出；不识别的 `sdl:version` 或 Gate A 白名单之外的 `sdl:` 扩展节点显式拒绝。
- **元数据与内联容器保全（P 类）**：`header/reference/internal-file`、`sdl:doc-info`（含 `cmt-defs`）、`sdl:tag-defs`/`fmt-defs`/`cxt-defs`/`node-defs`/`file-info`/`filetype-info`/`ref-files`、`sdl:seg` 溯源属性与子元素（`value`/`prev-origin`/`rep`）、`sdl:st` 结构标签及 `<mrk mtype="x-sdl-comment">` 批注对原样保全。
- **状态与锁定映射（M 类）**：
  - `@locked="true"` 与 `translate="no"` 保持只读，导出绝不覆盖；
  - `Draft`、`Translated`、`ApprovedTranslation`、`ApprovedSignOff` 双向映射：`ApprovedSignOff` 在未改动/重审写回时保持不降级；常规可写 SDLXLIFF 改译且未重新审校时，导出将 `@conf` 降级为 `Translated`（非空）或 `Draft`（清空），原文件省略 `@conf` 的未确认段写回仍省略 `@conf`；若单元同时携带未映射的 XLIFF 状态属性（`trans-unit/@approved`、`target/@state`、`status`、`state-qualifier`），公开接口与任务导出均在生成输出前拒绝写回，绝不导出失效核准；
  - 含 `<mrk mtype="x-sdl-comment">` 批注的译文段导入后保持只读、原样保留，强行编辑/清空或存在悬空 `@sdl:cid` 时显式拒绝；
  - `RejectedTranslation` / `RejectedSignOff` / `RejectedInternal` 与未知 `@conf` 显式拒绝。

## 明确不支持的范围

- **Trados Studio 实机互操作背书**：在获得真实 Trados Studio 2021/2022/2024 回读验证证据之前，任何版本均不得宣称「已通过 Trados Studio 验证」。
- **SDLPPX / SDLRPX 项目包**：项目包容器与 `.sdlproj` 不在本声明范围内；当前入口仅限单文件 `.sdlxliff`。
- **含目标批注或锁定的片段原地拆改**、未知 `sdl:version != "1.0"` 及 `Rejected*` 状态工作流。

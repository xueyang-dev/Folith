# TBX 与 Trados Studio 2026 `.ttb` 兼容说明

> 关联 Issue：`#461`  
> 目标范围：说明 Trados Studio 2026 将本地术语库从 `.sdltb` 切换为 `.ttb` 后对 Folith 用户的影响，明确术语交换继续以 TBX 为边界，且**不承诺直接读写 `.ttb`（或 `.sdltb`）**。

---

## 1. 发生了什么变化（Trados Studio 2026）

根据 RWS 官方文档（*Converting \*.sdltb termbases to the TTB format* 与 Trados Studio 2026 Termbases 文档）：

- Trados Studio 2026 用原生 64 位 **`.ttb`（Trados Termbase）** 格式替代了原本基于 32 位 Microsoft Access 的 **`.sdltb`** 本地术语库格式。
- 在 Trados Studio 2026 的本地工作流中，不再原生支持直接使用 `.sdltb` 文件，需要通过 Studio 2026 内置的 `Termbases view > Migrate Termbase > Migrate SDLTB to TTB` 进行迁移。
- **MultiTerm Desktop** 仍用于服务端 / GroupShare 术语库，不处理 `.ttb` 文件；而在 Studio 2026 中将 `.ttb` 反向迁移回 `.sdltb`（`Migrate TTB to SDLTB`）依赖本机安装 32 位 Microsoft Access。
- Trados Studio 2026 的 Termbases 工作流继续支持导入和导出 `*.tbx`、`*.xml`、`*.xlsx` 与 `*.csv`。

---

## 2. Folith 的能力边界（重要声明）

- **Folith 当前不读写 `.ttb` 与 `.sdltb` 二进制/专有术语库文件，也不承诺在后续版本中直接支持读写 `.ttb`（或 `.sdltb`）。**
- **Folith 与 Trados Studio 2026（以及其它 CAT 工具）之间的术语交换接口依然是 TBX（TermBase eXchange），同时支持 `.xlsx` 与 `.csv` 表格格式。**

在当前代码实现中：

- 术语库导入后缀定义为 `TERMBASE_SUFFIXES = (".xlsx", ".csv", ".tbx", ".tmx")`（见 [`folith/qt/adapter.py`](../folith/qt/adapter.py)），TBX 解析入口为 `parse_termbase_tbx`（见 [`folith/engine/glossary_checks.py`](../folith/engine/glossary_checks.py)）。
- 术语资产导出生成标准 TBX 文件 `terms.tbx`，并提供结构构筑与校验函数 `build_tbx` / `validate_tbx`（见 [`folith/assets.py`](../folith/assets.py)）。

---

## 3. 推荐的术语互操作与迁移路径

### 3.1 从 Trados Studio 2026（`.ttb`）迁移 / 导出到 Folith

1. 在 Trados Studio 2026 中打开对应术语库（若为旧版 `.sdltb`，先在 Studio 2026 中执行 `Termbases view > Migrate Termbase > Migrate SDLTB to TTB` 或先通过 MultiTerm 导出）。
2. 使用 Trados Studio 2026 的 Termbases 导出功能，将术语库导出为 **`*.tbx`**（或按需导出为 `*.xlsx` / `*.csv`）。
3. 将导出的 `.tbx`（或 `.xlsx` / `.csv`）直接导入 Folith 项目术语库。

### 3.2 从历史 `.sdltb` 迁移到 Folith

- 若仍在使用历史 `.sdltb` 且尚未迁移至 Studio 2026：可通过 MultiTerm Desktop 或对应导出流程先转换为 `.tbx` / `.xlsx` / `.csv`，再导入 Folith。
- 若已升级到 Trados Studio 2026：可先将 `.sdltb` 迁移为 `.ttb`，再由 Studio 2026 导出 `.tbx` 导入 Folith。

### 3.3 从 Folith 交付术语表给 Trados Studio 2026

1. 在 Folith 中导出术语资产 `terms.tbx`（由 `build_tbx` 生成并通过 `validate_tbx` 校验）。
2. 在 Trados Studio 2026 的 Termbases 视图中选择目标 `.ttb` 术语库并导入该 `*.tbx` 文件。

---

## 4. 迁移注意事项与已知元数据差异

经由 TBX（或 MultiTerm XML / 表格）在 Trados 生态与 Folith 之间流转时，专有字段与复杂术语条目可能存在信息裁剪：

- 仅包含 `<descrip>`、`<admin>` 等扩展管理字段，或同一语言下同一术语存在多条重复记录时，应参考 Folith 已有迁移实测报告：[`docs/tm-tb-migration-report-0.8.2.md`](tm-tb-migration-report-0.8.2.md)。
- 进行跨工具往返迁移前，建议保留原始 `.ttb` / `.sdltb` 备份，并在导入后抽检多义词条、禁用词/状态标签及自定义说明字段。

---

## 5. 参考来源

- RWS Trados Studio 2026 文档（`docs.rws.com`）：*Converting \*.sdltb termbases to the TTB format* 与 Termbases 导入/导出说明。
- 仓库内已有实现与迁移记录：
  - [`folith/qt/adapter.py`](../folith/qt/adapter.py)（`TERMBASE_SUFFIXES`）
  - [`folith/engine/glossary_checks.py`](../folith/engine/glossary_checks.py)（`parse_termbase_tbx`）
  - [`folith/assets.py`](../folith/assets.py)（`build_tbx`、`validate_tbx`、`"terms.tbx"`）
  - [`docs/tm-tb-migration-report-0.8.2.md`](tm-tb-migration-report-0.8.2.md)

# Gate 1 · Asset Migration（自动化）

基线 `ba6055e0`。状态：**自动化通过**。这不是 Trados / memoQ 实机迁移，也不是 Gate 6。

## 文件怎么挑的

工单要求先看 `tests/*tmx*`、`tests/*tbx*`、`tests/*tm_migration*`、`tests/*glossary*`。该 glob 实际只有四个测试文件，仓库里**没有** `tests/*tbx*`：

| 文件 | 是否当作 Gate 1 实跑 | 原因 |
| --- | --- | --- |
| `tests/tm_migration_report_test.py` | 是 | TMX / TBX（以及同文件里的 CSV / XLSX）语言对、分类计数、损失清单 |
| `tests/tm_fuzzy_tmx_import_test.py` | 是 | 真实 `import_tmx` 写入后再做相似原文检索 |
| `tests/glossary_tm_preservation_test.py` | 否，未执行 | 术语修订后撤回一条记忆，不产生迁移报告 |
| `tests/terminology_compiled_glossary_test.py` | 否，未执行 | `CompiledGlossary` 的等价与编译上界，不是 TBX 迁移 |

TBX 用例在 `tests/tm_migration_report_test.py` 里，不在单独文件里。

## 命令与结果

```text
QT_QPA_PLATFORM=offscreen venv/bin/python -m pytest -p no:cacheprovider -q --tb=line -ra tests/tm_migration_report_test.py
```

36 passed，0 skipped，0.77s，退出码 0。

```text
QT_QPA_PLATFORM=offscreen venv/bin/python -m pytest -p no:cacheprovider -q --tb=line -ra tests/tm_fuzzy_tmx_import_test.py
```

2 passed，0 skipped，0.44s，退出码 0。

同两文件的合并实跑：38 passed，1.38s，退出码 0。36+2=38，没有跳过。

`tests/tm_migration_report_test.py` 的 36 条里包含 CSV / XLSX 报告形状（`test_csv_report_counts_and_extra_column_loss_are_exact`、`test_xlsx_report_uses_the_same_structure_as_csv` 等）。本记录**不**把 36 拆成互斥的 TMX 小计和 TBX 小计。

## 与既有证据核对

[docs/evidence/tm-migration-0.8.2/README.md](../evidence/tm-migration-0.8.2/README.md) 是 #150 的报告快照，不是这次重新生成的。它写的计数与下面两条**本轮通过**的断言一致：

- `sample-tmx-report` / `metadata_rich.tmx`：`partial`；total 8 / imported 4 / conflict 1 / ineligible 1 / unsupported inline 1 / missing pair 1。
- `sample-tbx-report` / `metadata_rich.tbx`：`partial`；total 5 / imported 2 / language unknown 1 / language mismatch 1 / missing pair 1。

快照里的 `generated_at` 与 sha256 没有在这次重算。损失清单的文件级类别（`tmx_header`、`tbx_root_metadata`）和 TBX 条目级类别（`tbx_entry_metadata`）仍以 `affected: 1` 表示「这一份文件」，与该 README 的说明一致。

#461 的落盘文档是 [docs/tbx-trados-ttb-compatibility.md](../tbx-trados-ttb-compatibility.md)，不是 `docs/tbx-ttb-compatibility.md`。本 Gate **没有** `.ttb` / `.sdltb` / TBX V3 用例：测试树里没有这类用例。因此不能把「文档写了不支持」写成「本轮有一条红/绿测试钉住了 V3 或 `.ttb`」。

## 本轮成立的关键断言

以下数字来自用例源码，并且所在文件本轮退出码 0。目标语言夹具常量是 `TMX_TARGET = "简体中文"`。

`test_tmx_classified_counts_and_loss_inventory_are_exact`（`metadata_rich.tmx`）：

- `added == 4`，遗留 `skipped == 2`（冲突 + 无法处理的行内内容）。
- `counts`：total 8，imported 4，`skipped_conflict` 1，`skipped_ineligible` 1，`skipped_unsupported_inline` 1，`skipped_language_unknown` 0，`skipped_language_mismatch` 0，`skipped_missing_pair` 1，`skipped_write_failed` 0。
- 损失：`tmx_tu_attributes` affected 2，字段 `changeid` / `creationdate` / `creationid`；`tmx_prop` affected 1，字段 `client` / `domain`；`tmx_note` affected 1，字段 `explanation`；`tmx_tuv_attributes` affected 1，字段 `creationdate`；`tmx_extra_languages` affected 1，字段 `fr`；`tmx_header` affected 1，字段含 `adminlang`、`creationtool`、`srclang` 等文件头项。
- 同文件断言：总单元数 = imported + 全部 `skipped_*`。

`test_tbx_classified_counts_and_loss_inventory_are_exact`（`metadata_rich.tbx`）：

- 入库两条：`Skopos theory` → `目的论`，`fidelity` → `忠实性`（均为 locked / translate）。
- `counts`：total 5，imported 2，`skipped_language_unknown` 1，`skipped_language_mismatch` 1，`skipped_missing_pair` 1，其余跳过类为 0。
- 损失：`tbx_term_note` affected 2，字段 `termStatus`；`tbx_extra_languages` affected 1，字段 `fr`；`tbx_multiple_terms` affected 1，字段 `zh-CN`；`tbx_descrip` affected 1，字段 `definition`；`tbx_entry_metadata` affected 1，字段 `context` / `xref`；`tbx_root_metadata` affected 1。`metadata_loss.total_affected == 2`。`tbx_term_entry_attributes` affected 0。
- `language_pair.status == "partial_mismatch"`，`action == "warned"`，声明目标 `zh-CN` 与 `zh-TW`，`status` 报告值为 `partial`。

语言对（同一文件，本轮通过，目标均为简体中文，除非另注）：

- `zh` / `zh-CN` / `ZH-cn`：`added == 1`，`language_pair.status == "match"`。
- 声明 `en`、调用方 `English`：match。
- `zh-Hans`：仍导入 1 条，但 `status == "unverified"`、`action == "warned"`、警告码 `language_pair_unverified`。仓库没有 Hans/Hant 脚本推断，不能把 `zh-Hans` 说成已经证明等于 `zh-CN`。
- `zh-TW` / `en-US` / `en`（目标简体中文）：`ValueError`，消息含「语言不符」和「1 条」，不入库。

`test_tmx_end_to_end_retrieval_exact_and_normalized` 与 `tests/tm_fuzzy_tmx_import_test.py` 的两条用例把 `import_tmx` 的结果接到既有检索：导入不是只写报告。模糊文件断言候选 `provenance == "tmx_import"`。

失败路径同样在这 36 条里：解析失败不留部分导入；零导入仍是 `ValueError` 并附报告；语言对整体不符时不落库。

## 本 Gate 不能宣称的事

- 不能宣称任意厂商 TMX/TBX 无损迁入。报告状态可以是 `partial`，损失清单就是丢掉的部分。
- 不能宣称支持 TBX V3（`conceptEntry` / `langSec`）或 `.ttb` / `.sdltb`。见支持边界。导出侧 `build_tmx` 写的是 TMX 1.4 风格，`build_tbx` 写的是 TBX 2.0 风格 `martif`；那是代码事实，**本 Gate 没有另跑一条导出套件**。
- 不能宣称在 Trados Studio 或 memoQ 里打开过这些导入结果。

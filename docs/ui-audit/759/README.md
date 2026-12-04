# #759 · 准备页「交付内容」区重做（内容 × 格式矩阵）

分支 `feat/0.8.6-759-delivery-redesign`，基线 `origin/main` `5cfd28a1`。截图由真实主窗口
离屏渲染，数据为临时目录 + 合成任务（`Autumn-notes.epub` / `Autumn-notes.docx`），
不含任何真实用户数据。

## 最终矩阵（后端能力为准，不新写导出器）

| 内容 \ 格式 | DOCX | PDF | EPUB |
|---|---|---|---|
| 纯译文 | `deliver_plain_docx` | `deliver_pdf` | `deliver_epub`（可出） |
| 双语对照 | `deliver_bilingual_docx` | 不可用：双语 PDF 暂无导出能力 | 不可用：计划 #760 之后提供 |
| 标记术语与翻译难点 | `enable_annotate`（需先选双语 DOCX） | 不可用：只在双语 DOCX 提供 | 不可用 |
| 保留原格式 | `deliver_original_docx`（仅 DOCX 源） | `deliver_original_pdf`（仅 PDF 源） | 不可用：不写回 EPUB 原格式 |

- 不可用格子**不放勾选框**：显示「不可用」，悬停给完整原因（原因同时进无障碍描述）；
  源类型不匹配的格子（如 EPUB 源的原格式 DOCX）保留勾选框但禁用 + 悬停原因。
- 语言资产是一行芯片：术语表 XLSX、标准术语库 TBX、翻译记忆 TMX、结构化数据 JSONL。
- 摘要只出现一次：底部操作栏「将生成 N 个文件 …」，紧挨「开始翻译」；一个都没选时
  显示「至少选择一个交付文件」且开始按钮不可点。
- 预设（精简/标准/完整/自定义）已全部移除（`delivery_selector` 不再有 `presets` /
  `delivery_seg`），老任务里的 `delivery_preset` 字段照旧读入不报错。
- 新任务默认：纯译文 DOCX + 双语 DOCX + EPUB + 术语表 XLSX（4 个文件）；之后开始
  翻译时把勾选写进客户端设置 `delivery/last_selection`，下一个新任务带出；老任务
  仍以自己保存的 `delivery_config` 为准。

## CX-93 第 2 轮返修
- **记忆不丢**：开始翻译写回 `delivery/last_selection` 时只更新**本源可用**的格子；本源不可用的格子（如 EPUB 任务的原格式 DOCX）保留上次记录，下次 DOCX 任务仍带出。三步回归在 `qt_delivery_matrix_test.py`。
- **本源不可用格**（如 EPUB 源的保留原格式 DOCX/PDF）不再显示灰色勾选框：与永久不可用格一致，显示「不可用」+ 悬停/无障碍完整原因。准备页的卡片底端 `DeliverySummaryRow` 不再显示，摘要只留底部固定栏（紧挨「开始翻译」）；交付页补生成弹窗仍保留自己的摘要。
- **测试隔离**：`qt_task_setup_test.py` 的 `data_env` 增加了临时 `FOLITH_QT_SETTINGS_DIR`；另外 9 个会加载 pending 准备页的测试文件统一加了 autouse 临时设置 fixture；新增矩阵/记忆测试也全部用临时设置，不读/写宿主机 QSettings。

## CX-94 第 3 轮返修
- **文件数只在一处**：左侧「运行前摘要」不再写文件数（该标签置空并隐藏），全页唯一可见的文件数在底部固定栏（紧挨「开始翻译」）。回归 `qt_delivery_matrix_test.py::test_only_the_bottom_bar_shows_the_file_count`。
- **测试隔离补齐**：`tests/qt_task_setup_test.py` 增加整文件 autouse 临时 `FOLITH_QT_SETTINGS_DIR`（含导入用例）；全局扫描会加载 pending 准备页的测试文件后，又给 `qt_local_models_ui_test.py`、`qt_project_memory_test.py`、`qt_style_profile_test.py` 补了同样的隔离。现在没有任何准备页测试会读写宿主机 QSettings。

## 格式色（唯一来源）
`folith/qt/style.py` 的 `FORMAT_TONES` / `format_tone()` / `format_badge()`；交付面板的
文件标签与这里的矩阵列头、资产芯片共用同一张表。DOCX 蓝（accent）、PDF 红（danger）、
EPUB 冷色（info）、XLSX 绿（success）、TBX 紫（info）、TMX 蓝（accent）、JSONL 橙
（warning）。现有调色板没有独立青色 token（EPUB 用 info，PR 已注明）；格式名始终以
文字写出，颜色只是辅助，亮暗主题都取主题 token。

## 截图
| 文件 | 说明 |
|---|---|
| `759-{zh-CN,en,ar}-{light,dark}-epub.png` | 六语 × 亮暗，EPUB 源（原格式 DOCX 不可用） |
| `759-zh-CN-light-docx.png`、`759-en-light-docx.png` | DOCX 源例（保留原格式 DOCX 可用） |
| `759-hover-unavailable.png` | 悬停不可用格子的整窗截图 |
| `759-hover-unavailable-reason.png` | 悬停提示原文「保留原格式（DOCX）· 仅 DOCX 任务可用…」 |

## 验证
- `tests/qt_delivery_matrix_test.py`（9 条）：无预设控件、矩阵行列、纯译文 EPUB 可用、
  双语 PDF/EPUB 不可用且有原因、不可用格无障碍描述、资产芯片与格式色单源、记忆选择
  （临时设置）、不可用记忆格不勾选、老任务配置原样回读。
- 既有交付/准备页用例全量更新并跑绿：`qt_task_setup_test`（60）、`qt_delivery_summary_test`、
  `qt_setup_panel_poll_test`、`qt_delivery_supplement_test`（合计 88 passed）；
  `qt_review_layout_a11y`（7 语言默认宽度）、`qt_s3_layout_regression`（980/1280/1440）、
  `line_budget` 均通过。
- 静态门禁：`check_qt_layout_order` OK（0 new）、`check_ui_locales` 0 错、
  `qt_i18n_coverage` 七语 2054/2054 缺 0、`check_ruff_baseline` 0 new。

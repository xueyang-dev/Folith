# Gate 2 · CAT Round Trip（逐格式，自动化）

基线 `ba6055e0`。四种格式分开记。禁止收成「支持 CAT 格式」。XLIFF 2.0 一节按 2026-12-12 Q-2 实跑更新（基线 `f7243c91`），其余数字仍来自 `ba6055e0`。

平台：darwin，`QT_QPA_PLATFORM=offscreen`。这不是 Trados Studio 回读，也不是 memoQ 回读。

公共命令形态：

```text
QT_QPA_PLATFORM=offscreen venv/bin/python -m pytest -p no:cacheprovider -q --tb=line -ra <目标>
```

下面每一行都是一次独立进程，退出码都是 0，skipped 都是 0。

## XLIFF 1.2

命名空间 `urn:oasis:names:tc:xliff:document:1.2`，`version` 以 `1.` 开头。本格式**有**导入、改译写回、重开与结构校验的自动化，范围限于点名文件实际覆盖的样本。

| 文件 | passed | skipped | 墙钟 |
| --- | ---: | ---: | --- |
| `tests/p35_xliff_core_test.py` | 13 | 0 | 0.45s |
| `tests/xliff12_schema_validation_test.py` | 28 | 0 | 0.51s |
| `tests/xliff_writer_test.py` | 17 | 0 | 0.46s |
| `tests/p35_xliff_ui_test.py` | 10 | 0 | 6.09s |
| 合计 | 68 | 0 | — |

四文件合并实跑交叉核对：68 passed，12 warnings，7.25s。

`tests/xliff12_schema_validation_test.py` 不只有通用 1.2。它的通过条件是：OASIS XLIFF 1.2 strict / transitional XSD 上，原样导出**不新增**校验错误（原文件本身可以不过 strict）。同文件的 `test_dialect_noop_export_adds_no_schema_errors` 把 SDLXLIFF / MQXLIFF 的未改导出也放进这套 XSD。本记录不把 28 拆成互斥小计。SDL/MQ 的**改译**往返以下面两节为准，不并进这 68。

本轮成立的样本断言（`tests/p35_xliff_core_test.py`，通用 1.2 夹具，三单元：普通段、`locked="true"`、`translate="no"`）：

- 导入方言是 `xliff12`；`translate="no"` 进排除清单，原因 `translate_no`；锁定段 `readonly is True`；`pairs` 与 `paras` 各 2（锁定段占行，不翻译段不占）。
- 把第 0 段改成 `Salut` 后，用同一字节再导入：`created is False`，译文仍是 `Salut`（重开不丢编辑）。
- 不写译文的导出 `changed_count == 0` 且字节等于原文件。`write_targets=True` 时 `changed_count == 1`，写出的目标是 `Salut`，锁定段仍为 `<target>Garde &amp; garde</target>`，`source.bin` 不变。
- 把锁定段译文改掉再 `write_targets=True`：`ValueError` 匹配「锁定段」，目标路径上的已有字节不动。身份被改成 `forged` 时 `ValueError` 匹配「身份」。
- 仅扩展名是 `.sdlxliff` / `.mqxliff`、内容仍是这份**没有**方言命名空间的 1.2：全部行 `readonly`，导出字节等于原文；`write_targets=True` 抛出匹配「仅支持原字节」，且不改已写出的原文。扩展名不能打开方言写回。

`tests/xliff_writer_test.py` 钉的是从任务写出的 XLIFF 1.2（标准允许的 `datatype` / 语言、`trans-unit` 上的核准、排除段写成 `translate="no"` 而不是丢掉）。`tests/p35_xliff_ui_test.py` 是 offscreen 窗口里的导入/导出，含千单元响应，不是原生标题栏验收。

未在本格式命令里重跑、因此不计数字：`tests/xliff12_kernel_test.py`、`tests/xliff12_real_corpus_test.py`、`tests/xliff_any_export_test.py`。`tests/xliff_roundtrip_test.py` 的 1.2 用例也不在这 68 里；它的 2.0 子集计在下面 2.0 一节。

## XLIFF 2.0

命名空间 `urn:oasis:names:tc:xliff:document:2.0`，`version="2.0"`。**这是受限的自动化往返，不是独立 CAT 工具回读。** 公开入口 `core.import_xliff_task` / `export_xliff_task`（经 `folith.interop.xliff_wireup` 和 `folith.qt.xliff_io`）已接通「导入 → 任务 pairs → 编辑 → 原始格式导出 → 重导入」。只登记本仓库合成夹具实际覆盖的样本；不得写成「支持 XLIFF 2.0」或「已通过 Trados/memoQ」。

```text
QT_QPA_PLATFORM=offscreen venv/bin/python -m pytest -p no:cacheprovider -q --tb=line -ra \
  tests/xliff_roundtrip_test.py tests/xliff_wireup_test.py -k "xliff_20 or xliff20"
```

34 passed，64 deselected，0 skipped，0.99s，退出码 0（2026-12-12，darwin）。

夹具在 `tests/fixtures/xliff20/`：`mixed-inline-notes.xliff` 是两 `<file>`、多 `segment`、三级 `notes`、`translate="no"` 继承、`ph` / `pc` / `sc`+`ec` / `sm`+`em`、未知命名空间内联负载、`skeleton` / `originalData` 的合成样本；`reject-*.xliff` 分别覆盖未知命名空间容器、损坏 XML、缺 `<source>`、未知 `state`、缺 `srcLang`、缺 `trgLang`。夹具来源与边界写在 `tests/fixtures/xliff20/README.md`。

未改文件（`write_targets=False`）经公开导出后与输入字节相同。核心层未改往返的 `structural_diff == []`；改译至少 5 个 segment 后，`verify_roundtrip_xliff(...)["unexpected"] == []`，白名单差异只落在 target 子树或 `segment@state`。`translate="no"`（含 file/group/unit 继承）不写入；`notes` / `skeleton` / `originalData` 与未改 unit 原样保留；同一源字节重导入的 `xliff_instance_id` 不变。

已覆盖的安全边界：

- 多 `<file>`、单 `<unit>` 多 `<segment>` 都有对位；`file@id` 是身份的一部分。空源文、纯空白、纯 inline 的 segment 也各占一行，`pairs` / `paras` / `report.accepted` 三者一致。
- inline `ph` / `cp` / `pc` / `sc/ec` / `sm/em` 用编号占位符；target 代码按 `id`/`startRef` 绑定回源代码，缺占位符按 Tag QA 拒绝。
- target 含 XML 注释/处理指令时未改往返保留，编辑或清空显式拒绝（与 1.2 同一规则）。
- 显式拒绝：`<file>` 缺 `id` 或 id 重复、根缺 `trgLang` 且调用方未指定目标语言、`<ignorable>`、未知容器命名空间（含根）、DOCTYPE/DTD、`segment@state` 不在 `initial/translated/reviewed/final`、编辑带 `subState` 或其他未映射状态属性的 segment、`ec/em` 的 `startRef` 找不到开始标记、以及 `version` 不是字面 `2.0` 的 2.x 文件；错误含原因与行号。
- 失败在写目标文件前发生；公开导出的临时文件 + replace 保证已有目标字节不被半写覆盖。

未验范围（不能冒领）：

- **没有官方 XLIFF 2.0 XSD 校验。** 仓库里只有 `tests/fixtures/xliff12/schema/` 的 1.2 原件；2.0 XSD 不在仓库内，本切片**没有下载**，也没有在校验时联网。2.0 的独立校验只有 XML 解析（禁 DTD / 实体 / 网络）、确定性结构 diff、Tag QA 与本目录的显式拒绝断言。
- **没有 Trados Studio / memoQ / 其他 CAT 工具回读**；也没有真实 2.0 语料。
- **没有 macOS/Windows 双平台原生界面实机验收**；只有 offscreen 的公开入口与格式显示测试。
- 2.0 的 CAT 专有扩展、`<ignorable>`、2.x 其他版本、`.mqxlz` 等仍未纳入。

## SDLXLIFF

识别条件不是扩展名，而是 `http://sdl.com/FileTypes/SdlXliff/1.0` 与 `sdl:version="1.0"`。样本是四份 Apache-2.0 厂商文件：`QuotesSample.docx.sdlxliff`、`SamplePhotoPrinter.doc.sdlxliff`、`TTSExample.docx.sdlxliff`、`quickplace.docx.sdlxliff`。**未经 Trados Studio 实机回读。**

| 文件 | passed | skipped | 墙钟 |
| --- | ---: | ---: | --- |
| `tests/sdlxliff_roundtrip_slice_a_test.py` | 9 | 0 | 0.45s |
| `tests/sdlxliff_roundtrip_slice_b_test.py` | 17 | 0 | 0.57s |
| `tests/sdlxliff_fixture_audit_test.py` | 3 | 0 | 0.10s |
| 合计 | 29 | 0 | — |

三文件合并实跑交叉核对：29 passed，5 warnings，1.27s。

对应关系（按本轮通过的用例名，不另造指标）：

- 未修改往返：`test_apache2_sdlxliff_fixtures_pass_noop_roundtrip_gate` 对四份样本要求 `dialect == "sdlxliff"`、`verify_roundtrip_xliff` 的 `ok is True`、`diff_count == 0`、`unexpected == []`。
- 改译往返与状态：Slice B 的 `test_apache2_sdlxliff_fixtures_edited_roundtrip_gate_b`、`test_conf_bidirectional_mapping_downgrade_and_signoff_preservation`。`Rejected*` 与未知 `@conf` 由 `test_rejected_and_unknown_conf_are_explicitly_refused` 拒绝。
- 锁定与批注：`test_locked_sdl_seg_cannot_be_overwritten_on_roundtrip`、`test_x_sdl_comment_preserved_untouched_and_refused_on_edit_or_orphan_cid`。
- 假方言：没有声明该命名空间时保持只读（`test_fake_sdlxliff_without_declared_xmlns_stays_readonly`）。`sdl:version="2.0"` 与白名单外的 `sdl:` 节点在 Slice A 被拒绝。
- 重开：Slice B 含任务导入后写回路径（`test_core_sdlxliff_roundtrip_and_readonly_safety_gates`）。这是自动化重开/再导出，不是 Trados 打开。
- `tests/sdlxliff_fixture_audit_test.py` 只读核对样本结构与兼容矩阵一致（例如 QuotesSample 根上 `version="1.2"` 且 `sdl:version="1.0"`）。它自己的文件头写明：不做导入/写回，不承诺格式支持。

既有口径见 [docs/sdlxliff-support-boundary.md](../sdlxliff-support-boundary.md)。本单不放宽该文的拒绝项。

界面侧的 SDL 写回提示与「未改导出字节相同」在 MQ 一节的 `tests/p36_ui_export_spot_test.py` 里，计在 MQ 表的 10 条中，不重复加进这 29。

## MQXLIFF

识别条件是根 `<xliff>` 或顶层 `<file>` 上的命名空间 URI 字面量 `MQXliff`（不是 URL）。底层仍是 XLIFF 1.2。样本含五份 MIT 真实导出：`document.mqxliff`、`locked.mqxliff`、`mt.mqxliff`、`pe.mqxliff`、`translation_status.mqxliff`，外加合成样本。**未经 memoQ 桌面客户端实机回读。**

| 文件 | passed | skipped | 墙钟 |
| --- | ---: | ---: | --- |
| `tests/mqxliff_roundtrip_slice_a_test.py` | 9 | 0 | 0.73s |
| `tests/mqxliff_roundtrip_slice_b_test.py` | 11 | 0 | 0.59s |
| `tests/mqxliff_fixture_audit_test.py` | 2 | 0 | 0.10s |
| `tests/p36_ui_export_spot_test.py` | 10 | 0 | 15.85s |
| 合计 | 32 | 0 | — |

没有把这四个文件和 XLIFF 2.0 放进同一个进程，所以没有「MQ+2.0」的合并总数。

对应关系：

- 未修改往返：`test_mit_mqxliff_fixtures_pass_slice_a_noop_roundtrip_gate`。
- 改译与状态：`test_mit_mqxliff_fixtures_edited_roundtrip_gate_b`、`test_mq_status_bidirectional_mapping_downgrade_and_review_preservation`。未采样状态（含 Reviewer2 / Reviewer3）在 Slice A 被显式拒绝。
- 锁定：`mq:locked="locked"` 不能被覆盖（`test_locked_mqxliff_segments_cannot_be_overwritten`）。
- 假方言：扩展名或 `<note>` 里的 `MQXliff` 字样，即使传入 `roundtrip=True`，仍只读（`test_spoof_mqxliff_extension_or_note_text_stays_readonly_even_with_roundtrip_true`）。
- 审计文件只核对样本结构与 [docs/mqxliff-gate-a-compatibility-matrix.md](../mqxliff-gate-a-compatibility-matrix.md) 一致，文件头写明不承诺格式支持。矩阵 §4/§5 仍把 memoQ 对照实验和 Gate 6 第三类试验标成未完成；Slice B/C 的自动化没有取代那段。
- `tests/p36_ui_export_spot_test.py`（10 passed，offscreen 真窗口，未设置截图目录，因此本轮没有截图）：
  - `QuotesSample.docx.sdlxliff` 与 `locked.mqxliff` 同时存在只读行和可编辑行；未改导出字节等于用户选中的文件。
  - SDL 交付面板可见写回，原因文本含「经样本集验证的受限双向兼容，未经 Trados Studio 验证」。
  - MQ 在 `roundtrip is True` 时可见写回，原因文本含「经样本验证的受限双向兼容，未经 memoQ 实机验证」，且不含「只支持原样导出」。
  - 第 0 行（锁定）编辑器只读，提交与重译按钮不可用。
  - `test_sdlxliff_target_writeback_from_ui_matches_kernel_export`：把 `TTSExample.docx.sdlxliff` 第 0 段写成 `Ziel und Umfang [SliceC]` 后，界面导出字节等于 `core.export_xliff_task(..., write_targets=True)`。
  - `test_mqxliff_target_writeback_from_ui_matches_kernel_export` 对 MQ 做同样的「界面字节 = 内核字节」核对。
  - 去掉 `roundtrip` 键、伪造命名空间、或带被拒绝的 `mq:` 扩展时，不显示写回，也不打开可写任务。

既有口径见 [docs/memoq-support-boundary.md](../memoq-support-boundary.md)。本单不放宽该文的拒绝项（MQOUT / MQBACK、memoQ Server、split/join、Reviewer2/3、`.mqxlz`）。

## 四种格式对照

| 格式 | 未修改往返 | 改译往返 | 重开 | 结构校验 | 实机客户端 |
| --- | --- | --- | --- | --- | --- |
| XLIFF 1.2 | 有（原样导出不新增 XSD 错误；不写译文时字节相同） | 有（点名用例） | 有（同一 `source.bin` 再导入保留 `Salut`） | 有（strict/transitional，条件是不新增错误） | 未做 |
| XLIFF 2.0 | 有（合成夹具；公开入口不写译文时字节相同） | 有（≥5 segment，仅 target 与 `segment@state`） | 有（同源字节重导入身份稳定） | 有（结构 diff 白名单；**无官方 XSD**） | **未在 Trados/memoQ 等 CAT 回读** |
| SDLXLIFF | 有（四份 Apache-2.0 样本 `diff_count == 0`） | 有（Slice B，白名单内） | 有自动化任务路径；无 Trados | 有（未改 diff 为空；审计钉住样本结构） | **未在 Trados Studio 回读** |
| MQXLIFF | 有（MIT 样本 Slice A） | 有（Slice B；界面导出等于内核） | 有自动化；无 memoQ | 有（未改 diff；审计钉住样本结构） | **未在 memoQ 回读** |

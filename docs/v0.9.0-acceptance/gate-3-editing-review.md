# Gate 3 · Editing & Review（自动化）

基线 `ba6055e0`。状态：**点名自动化通过**。issue #153 正文还要求一名专业译员（或按专业流程操作的维护者）完成一份真实双语任务并记下操作路径。**那一次人工走查没有做。** 本文件不能把 Gate 3 标成验收完成。

全流程用例 `test_full_slice_import_translate_edit_review_deliver_reopen` 使用本地 `StubEndpoint`，不是真实模型，也不是译文质量证据。

## 命令与结果

八个文件各一次，外加一次合并。合并进程：

```text
QT_QPA_PLATFORM=offscreen venv/bin/python -m pytest -p no:cacheprovider -q --tb=line -ra \
  tests/tm_fuzzy_matching_test.py tests/tm_candidate_insert_test.py \
  tests/concordance_test.py tests/propagation_test.py \
  tests/propagation_adopt_test.py tests/qa_decision_e2e_test.py \
  tests/review_export_test.py tests/qt_client_adapter_test.py
```

169 passed，0 skipped，17 warnings，31.15s，退出码 0。

逐文件（各自退出码 0，skipped 都是 0）相加也是 169：

| 文件 | 覆盖 | passed | 墙钟 |
| --- | --- | ---: | --- |
| `tests/tm_fuzzy_matching_test.py` | 精确 / 规范化 / 模糊分数、阈值、语言不符不给候选 | 35 | 0.41s |
| `tests/tm_candidate_insert_test.py` | 候选卡片插入、只读段拒绝采纳、同源传播预览只读 | 14 | 3.33s |
| `tests/concordance_test.py` | 原文/译文 Concordance、零模型调用、5 万条上界用例 | 25 | 0.90s |
| `tests/propagation_test.py` | #151 相同原文传播预览，不改 pairs | 8 | 0.43s |
| `tests/propagation_adopt_test.py` | #151 单次事务采纳；跳过锁定/已审/受保护段 | 10 | 0.66s |
| `tests/qa_decision_e2e_test.py` | QA 发现、决定、候选，以及重开后仍在 | 7 | 0.40s |
| `tests/review_export_test.py` | 审校导出；重开后文本一致，未改段不被标成已改 | 7 | 0.42s |
| `tests/qt_client_adapter_test.py` | 适配器全流程：导入、翻译、编辑、审校、交付、重开 | 63 | 26.61s |

工单点名的四个文件都在表里。后四个是「候选插入、同源传播、QA、导出与重开」所对应的现成用例，不是另起的门槛。

`test_concordance_benchmark_50k_bounded_and_responsive` 在这 25 条里通过。pytest 没有打印该用例内部的毫秒数，这里不补一个未输出的时延。

## 本轮成立的关键断言

精确与模糊（`test_golden_exact_and_normalized_are_100_and_rank_first`）：

- 与查询相同，以及只差排版空白的命中：前两条 `score` 为 100 和 100，`kind` 为 `exact` 与 `normalized`。
- 其后若有候选，分数 `<= 99` 且 `kind == "fuzzy"`。
- 参数化黄金集把分数钉在独立期望上（例如英文侧 k=14 → 85，k=23 → 75，k=24 → 74），容差是用例里的 `SCORE_TOLERANCE`，本单没有改它。
- `test_missing_or_wrong_target_language_never_yields_candidates`、`test_unreviewed_and_withdrawn_records_are_not_candidates`：语言不对、未审、已撤回都不进候选。

Concordance：`test_concordance_source_direction_search` 与 `test_concordance_target_direction_search` 通过；`test_concordance_zero_model_calls` 通过。检索不是再叫一次模型。

候选插入：`test_cards_render_and_insert_with_one_undo` 通过；`test_adopting_a_candidate_into_a_readonly_segment_is_refused` 通过。只读段不能靠采纳候选绕过。

同源传播预览（`test_preview_classifies_without_mutating`）：八次相同原文里，预览后 `pairs` 与调用前相等；`source_occurrences == 8`；可替换行只有 index 1；已相同的是 index 2；受保护（人工改写、已审、只读、锁定）是 3–6；排除是 7。`test_readonly_scope_exposes_no_batch_adoption_entrypoints` 断言 `folith.propagation` 上不存在 `apply_source_propagation`、`apply_source_propagation_exclusive`、`stage_source_propagation`。该文件 8 条全部通过。采纳走 `tests/propagation_adopt_test.py` 的单次事务，跳过受保护段，失败要回滚。

QA 与重开：`test_g_findings_decisions_and_candidates_survive_reopen` 通过。`test_c_terminology_conflict_stages_candidate_without_touching_text` 通过：术语冲突只暂存候选，不改正文。`test_reopen_matches_current_text_and_unchanged_is_never_modified`：从磁盘重新装入后，导出的 `current_target` 等于状态里的译文，且未改段 `modified is False`。

适配器全流程在 `tests/qt_client_adapter_test.py` 的 63 条之内，用的是真实 DOCX 字节和 stub 翻译端点，然后编辑、审校、交付、再打开。同文件还有 `test_delivered_files_keep_tricky_unicode_exactly`（交付文件码点级保留混合文稿）。这些是自动化，不是译员计时，也没有操作次数。

## 不能从本 Gate 推出的数字

- 没有交付成功率、没有操作次数、没有耗时、没有人工修订比例。那些是 Gate 6 的字段，本单空着。
- 没有在 Trados 或 memoQ 里走编辑—确认—导出。
- offscreen 窗口不是 Gate 5 的原生客户端。

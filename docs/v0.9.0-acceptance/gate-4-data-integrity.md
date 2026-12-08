# Gate 4 · Data Integrity（自动化）

基线 `ba6055e0`。状态：**点名自动化已实跑**。87 passed，20 skipped。跳过不是失败，也不是把缺口改成通过。`docs/invariants.md` 里仍标「缺」的三条保持为缺。

## 命令与结果

```text
QT_QPA_PLATFORM=offscreen venv/bin/python -m pytest -p no:cacheprovider -q --tb=line -ra \
  tests/invariants_guard_test.py tests/state_journal_test.py \
  tests/human_edit_context_test.py tests/delivery_snapshot_test.py \
  tests/red_team_acceptance_test.py tests/line_budget_test.py
```

合并进程：87 passed，20 skipped，5 warnings，40.37s，退出码 0。
跳过摘要只有一行：`SKIPPED [20] tests/state_journal_test.py:1109: Windows repetition of the #441 flake`。

逐文件：

| 文件 | passed | skipped | 墙钟 | 退出码 |
| --- | ---: | ---: | --- | ---: |
| `tests/invariants_guard_test.py` | 4 | 0 | 0.43s | 0 |
| `tests/state_journal_test.py` | 36 | 20 | 1.81s | 0 |
| `tests/human_edit_context_test.py` | 9 | 0 | 0.38s | 0 |
| `tests/delivery_snapshot_test.py` | 14 | 0 | 1.45s | 0 |
| `tests/red_team_acceptance_test.py` | 18 | 0 | 34.63s | 0 |
| `tests/line_budget_test.py` | 6 | 0 | 0.08s | 0 |
| 合计 | 87 | 20 | — | — |

4+36+9+14+18+6=87。20 条跳过全部来自 `test_replaced_journal_reloads_cold_repeatedly`，`@pytest.mark.skipif(os.name != "nt", reason="Windows repetition of the #441 flake")`，`attempt` 为 `range(20)`。本次 `sys.platform` 是 darwin，所以这 20 次 Windows 重复**没有执行**。同文件的 `test_replaced_journal_reads_share_one_stale_timestamp` 不带该 skip，随 36 条通过：它用替换时钟钉住「两次读取同一日志的过期时间戳一致，且读路径不查墙钟」。不能把「Windows 重复 20 次」写成已在本机跑过。

## 清单核对（`docs/invariants.md`，本基线原文）

本单没有改这份清单。状态以文件为准。

### 仍标「缺」（第 7 节）

| 编号 | 清单陈述 | 守护测试 | 状态 |
| --- | --- | --- | --- |
| INV-T5 | 模型不遵守锁定术语时，输出侧确定性检查必须拦截/修复 | — | **缺** |
| INV-L5 | 暂停状态跨进程重启保持（重开后仍是 paused，且没有 worker 时不会变 running） | — | **缺** |
| INV-E6 | DOCX/EPUB/PDF 产物的内容等价（不含归档时间戳、EPUB `dcterms:modified`、PDF trailer ID）在重建之间稳定 | — | **缺** |

第 7 节还有一条**没有编号**的缺口：术语替换与人工改写并发时的顺序。`test_stale_preview_and_undo_do_not_overwrite_later_edits` 只覆盖预览过期，两个写者同时到达没有用例。本单同样没有补上。

INV-T1 只钉提示词优先级，不能拿来填 INV-T5。INV-E1 只钉冻结快照字节，不能拿来填 INV-E6。`tests/invariants_guard_test.py` 自己写明：文本类重复导出只比较 `bilingual.jsonl`、`segment_evidence.jsonl`、`review_report.md`、`terms.tbx`；DOCX/EPUB/PDF 带时间戳和 PDF ID，不在 INV-E5 里冒充可复现。

### 本轮跑到的、清单里写着「已有测试 / 本单新增」的守卫

这些是点名文件里**通过**的用例，不是新做的变异实验（清单开头已经说明：旧条目没有逐条做变异实验）。

| 编号 | 本轮见到的守护 | 结果 |
| --- | --- | --- |
| INV-J1 | `test_replay_is_idempotent` | 在 `state_journal_test.py` 的 36 passed 内 |
| INV-J2 | `test_replay_never_calls_a_model` | 同上 |
| INV-J3 | `test_incremental_replay_equals_full_replay`、`test_suffix_replay_equals_full_replay_with_candidate_updates` | 同上 |
| INV-J4 | `test_truncated_tail_line_is_dropped`、`test_corrupt_middle_line_stops_replay_instead_of_skipping` | 同上 |
| INV-J6 | `test_gap_salvages_pairs_but_no_side_list` | 同上 |
| INV-J7 | `test_crash_after_append_before_snapshot_recovers_without_model_calls`、`test_crash_during_compaction_leaves_a_complete_truth_path`、`test_replay_after_snapshot_does_not_duplicate_pairs` | 同上 |
| INV-H1（journal 侧） | `test_human_edit_wins_over_older_generated_records` | 同上 |
| INV-H2 | `test_editing_a_tm_approved_segment_drops_the_stale_acceptance`、`test_downstream_generation_context_sees_the_edited_text` | `human_edit_context_test.py` 9 passed |
| INV-H4 | `test_an_edit_touches_only_its_own_segment` | `invariants_guard_test.py` 4 passed |
| INV-E1 | `test_mutation_keeps_old_bytes_and_second_approval_creates_new_version` | `delivery_snapshot_test.py` 14 passed |
| INV-E2 | `test_configured_delivery_builds_every_selected_format_and_nothing_else` | 同上 |
| INV-E4 | `test_the_bilingual_export_keeps_every_segment_in_order` | invariants 4 passed |
| INV-E5 | `test_the_text_assets_depend_only_on_the_state` | 同上。只覆盖上面列出的文本资产 |
| INV-K4 | `test_delivery_assets_carry_no_credential_material` | 同上。canary 是用例内的合成串 |

INV-E3（锁定单元拒绝改写）的守护在 `tests/p35_xliff_core_test.py::test_locked_mutation_and_identity_corruption_refused`，记在 Gate 2，不重复计进这 87。

INV-J5 的清单文字仍写「`tests/state_journal_statemachine_test.py` … 待合」。INV-J8 仍写「已有测试（#725 待合）」。该测试文件**已经在 `ba6055e0` 工作树里**，但清单正文没有改掉「待合」，而且**本 Gate 命令没有跑它**。不能把 J5 的状态机侧或 J8 记成这次通过。

`tests/red_team_acceptance_test.py` 18 passed，其中包括 `test_accept_risk_not_tmx_trusted`（接受风险不等于 TMX 可信记忆）、`test_freeze_gate_backend_enforced`、`test_hostile_xml_and_json_assets`、`test_crash_recovery_no_duplicate_tm`。没有从输出里摘内部计时。

`tests/line_budget_test.py` 6 passed。阈值仍是该文件里的 `LINE_BUDGETS`：`core.py` 15395，`folith/qt/views.py` 7873，`folith/qt/adapter.py` 6916，`folith/qt/window.py` 4852。本单没有改这四个文件，也没有抬阈值。通过只说明行数不超过这些上限；pytest 没有打印当前行数，这里不补一个未测量的当前值。

## 本 Gate 拒绝被说成的事

- 不是「所有不变量都有测试」。T5、L5、E6 仍缺。
- 不是二进制交付物可复现。E6 仍缺。
- 不是 Windows 上已经把 #441 的 20 次重复跑绿。
- 不是 Gate 5，也不是 Gate 6。

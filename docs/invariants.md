# 不变量清单（#470）

来源：issue **#470**「Invariant list with one test per invariant」（路线图
`Agent constraints · layer 2`）。这里每条不变量占一行：**编号、陈述、守护它的测试
（`文件::用例`）、状态**。判定标准只有一条：**把这条保护破坏掉，列出的用例必须变红**。
做不到就直接标「缺」，不拿只是路过相关代码的用例充数。

本单新增的四条都做过「不是空跑」的确认：INV-E5 用一个替换的时钟函数证明重导出确实只差时间戳
（时钟没有真的换掉时这条用例会自己失败）；INV-K4 先证明产物里能读到状态派生的文本（job id），
再断言凭据不存在；INV-H4 与 INV-E4 直接拿产品输出与状态逐段比对，改错一段或丢掉一段都会红。
「已有测试」条目是按用例名与断言内容归档的，**没有逐条做变异实验**——要升格成硬门槛时应先补做。

状态取值：

| 状态 | 含义 |
|---|---|
| 已有测试 | 本单之前就在仓库里，且确实是这条不变量的守卫 |
| 本单新增 | B-132 补的四条，在 `tests/invariants_guard_test.py` |
| 缺 | 没有直接守护；见第 7 节「已知缺口」 |

> 两处引用指向 B-131（PR #725）新增的 `tests/state_journal_statemachine_test.py`；该 PR 与本单同批合入，合入前这两条引用在主检出里还不存在（清单里已标「待合」）。

`docs/invariants.md` 是清单本身，不是发布门槛：它记录「现在被什么钉住、什么没被钉住」，
让下一次改这条路径的人先看有没有守卫。

## 1 持久化与 journal 回放

对应 #470 的「journal replay is equivalent」。

| 编号 | 陈述 | 守护测试 | 状态 |
|---|---|---|---|
| INV-J1 | 回放是纯函数 `(snapshot, journal)`：同一条记录应用两次与一次等价 | `tests/state_journal_test.py::test_replay_is_idempotent` | 已有测试 |
| INV-J2 | 回放从不调用模型、从不改写快照 | `tests/state_journal_test.py::test_replay_never_calls_a_model` | 已有测试 |
| INV-J3 | 增量/后缀回放与全量回放得到同一份事实 | `tests/state_journal_test.py::test_incremental_replay_equals_full_replay`、`::test_suffix_replay_equals_full_replay_with_candidate_updates` | 已有测试 |
| INV-J4 | 截断的尾行丢弃；中间行损坏则停止回放，绝不跳过一条改动 | `tests/state_journal_test.py::test_truncated_tail_line_is_dropped`、`::test_corrupt_middle_line_stops_replay_instead_of_skipping` | 已有测试 |
| INV-J5 | 只有快照已包含每一条记录时才 retire journal；没有快照覆盖的记录一条都不能删 | `tests/state_journal_test.py::test_journal_is_retired_only_after_the_snapshot_covers_it`（states 侧）＋ `tests/state_journal_statemachine_test.py::test_journal_lifecycle_state_machine` 的 `refuse_rotation`（守卫侧，B-131 #725，待合） | 已有测试 |
| INV-J6 | 一条记录若有侧表 base 对不上：整条不生效，但已提交译文仍被 salvage，且报告 gap | `tests/state_journal_test.py::test_gap_salvages_pairs_but_no_side_list` | 已有测试 |
| INV-J7 | 六类崩溃路径（append 前/后、compaction 中……）都留下完整、不重复的事实路径 | `tests/state_journal_test.py::test_crash_after_append_before_snapshot_recovers_without_model_calls`、`::test_crash_during_compaction_leaves_a_complete_truth_path`、`::test_replay_after_snapshot_does_not_duplicate_pairs` | 已有测试 |
| INV-J8 | 崩溃/重启/续跑/轮换的**任意**动作序列之后：人工译文不被覆盖、回放等价、cursor 不回退 | `tests/state_journal_statemachine_test.py::test_journal_lifecycle_state_machine`（B-131 #725，待合） | 已有测试（#725 待合） |

## 2 任务生命周期

| 编号 | 陈述 | 守护测试 | 状态 |
|---|---|---|---|
| INV-L1 | 暂停在操作边界生效，继续能接着跑完 | `tests/runtime_pause_test.py::test_pause_waits_between_operations_and_continues` | 已有测试 |
| INV-L2 | 没有 worker 时暂停不得把状态写成「成功/已完成」 | `tests/runtime_pause_test.py::test_pause_does_not_claim_success_without_worker` | 已有测试 |
| INV-L3 | 同一文档 + 同一本地化上下文续的是同一个任务；换项目/语言就是另一个任务 | `tests/task_identity_test.py::test_same_document_same_context_resumes_the_same_task`、`::test_same_document_in_another_target_language_is_an_independent_task` | 已有测试 |
| INV-L4 | 已经结束的任务不会被当成「心跳过期」重新拉起 | `tests/runtime_heartbeat_recovery_test.py::test_old_false_stall_is_reconciled_and_cannot_restart` | 已有测试 |
| INV-L5 | 暂停状态跨进程重启保持（重开后仍是 paused，且没有 worker 时不会变 running） | — | 缺 |

## 3 术语

对应 #470 的「locked segments are read-only」在术语侧的表现。

| 编号 | 陈述 | 守护测试 | 状态 |
|---|---|---|---|
| INV-T1 | 系统提示里锁定术语优先于通用译法 | `tests/translation_quality_084_test.py::test_translator_system_keeps_locked_term_priority` | 已有测试 |
| INV-T2 | 术语修订只产生候选、不写正文；采纳只写预览过的段落 | `tests/term_revision_test.py::test_staging_creates_candidates_and_writes_no_text`、`::test_selected_only_adoption_writes_previewed_segments` | 已有测试 |
| INV-T3 | 术语替换/撤销不碰无关段落，也不覆盖之后的人工改写 | `tests/terminology_replacement_test.py::test_batch_apply_and_undo_preserve_unrelated_segments`、`::test_stale_preview_and_undo_do_not_overwrite_later_edits` | 已有测试 |
| INV-T4 | 受保护的段落（人工改写过）永不被术语修订暂存或写入 | `tests/term_revision_test.py::test_protected_segments_are_never_staged_or_written` | 已有测试 |
| INV-T5 | 模型不遵守锁定术语时，输出侧确定性检查必须拦截/修复 | `tests/terminology_freeze_inv_t5_794_test.py::test_inv_t5_locked_term_source_leak_blocking_and_auto_repair`、`::test_inv_t5_persistent_locked_term_violation_blocks_delivery_and_tm`、`::test_inv_t5_human_edited_segment_is_never_silently_overwritten` | 已有测试 |

## 4 人工改写

对应 #470 的「human translations are never overwritten」。

| 编号 | 陈述 | 守护测试 | 状态 |
|---|---|---|---|
| INV-H1 | 人工译文不会被更早的生成记录回放覆盖 | `tests/state_journal_test.py::test_human_edit_wins_over_older_generated_records`；随机序列侧见 `tests/state_journal_statemachine_test.py`（B-131 #725，待合） | 已有测试 |
| INV-H2 | 人工改写会清掉旧 acceptance，后续上下文读的是新文本 | `tests/human_edit_context_test.py::test_editing_a_tm_approved_segment_drops_the_stale_acceptance`、`::test_downstream_generation_context_sees_the_edited_text` | 已有测试 |
| INV-H3 | 人工改写过（受保护）的段落不会被术语修订改写 | `tests/term_revision_test.py::test_protected_segments_are_never_staged_or_written` | 已有测试 |
| INV-H4 | 一条人工改写只改它自己那一段：其他段落的事实字段与 `paras` 不变 | `tests/invariants_guard_test.py::test_an_edit_touches_only_its_own_segment` | 本单新增 |

## 5 导出与交付

对应 #470 的「a frozen delivery package does not change」。

| 编号 | 陈述 | 守护测试 | 状态 |
|---|---|---|---|
| INV-E1 | 冻结之后的快照字节不再改变；第二次确认产生新版本、旧字节仍在 | `tests/delivery_snapshot_test.py::test_mutation_keeps_old_bytes_and_second_approval_creates_new_version` | 已有测试 |
| INV-E2 | 交付产物集合恰好是配置选中的格式，不多不少 | `tests/delivery_snapshot_test.py::test_configured_delivery_builds_every_selected_format_and_nothing_else` | 已有测试 |
| INV-E3 | XLIFF 锁定单元拒绝改写入口（锁定段只读） | `tests/p35_xliff_core_test.py::test_locked_mutation_and_identity_corruption_refused` | 已有测试 |
| INV-E4 | 双语导出按原顺序、逐段带自己的原文与当前译文；未译段落导出空译文而不是被丢掉/并段 | `tests/invariants_guard_test.py::test_the_bilingual_export_keeps_every_segment_in_order` | 本单新增 |
| INV-E5 | 文本类交付产物只取决于状态；重导出只允许时间戳字段不同 | `tests/invariants_guard_test.py::test_the_text_assets_depend_only_on_the_state` | 本单新增 |
| INV-E6 | DOCX/EPUB/PDF 产物的**内容等价**（不含归档时间戳、EPUB `dcterms:modified`、PDF trailer ID）在重建之间稳定 | — | 缺 |

## 6 凭据与隐私

对应 #470 的「keys never leak」。

| 编号 | 陈述 | 守护测试 | 状态 |
|---|---|---|---|
| INV-K1 | 模型错误在落盘前脱敏，回显密钥的 4xx 响应不会原样持久化 | `tests/error_redaction_test.py::test_a_rejected_body_echoing_the_key_is_redacted_before_it_persists` | 已有测试 |
| INV-K2 | 备份里命中当前密钥的冻结快照整版丢弃 | `tests/cx36_round3_test.py::test_frozen_version_with_a_live_secret_is_dropped_whole` | 已有测试 |
| INV-K3 | 备份 ZIP 里没有 URL userinfo 凭据 | `tests/cx35_url_credentials_round2_test.py::test_full_backup_zip_carries_no_url_credential` | 已有测试 |
| INV-K4 | 交付产物里没有任何凭据材料（连接配置、URL userinfo、`api_key` 字段） | `tests/invariants_guard_test.py::test_delivery_assets_carry_no_credential_material` | 本单新增 |

## 7 已知缺口（标「缺」的，留给后续）

本单补了四条（INV-H4 / E4 / E5 / K4），`INV-T5` 已由 #794 Slice 1（`tests/terminology_freeze_inv_t5_794_test.py`）补齐。下面这些**没有**直接用例，按优先级排列：

1. **INV-L5 暂停状态跨重启**。`runtime_pause_test.py` 钉的是暂停/继续与「不假装成功」；
   「保存后重新打开仍是 paused、且没有 worker 时不会被改成 running」这条跨装载性质没有用例。
2. **INV-E6 二进制产物的内容等价**。冻结快照本身是字节稳定的（INV-E1），但重建出来的
   DOCX/EPUB/PDF 字节带归档时间戳、`dcterms:modified` 与 PDF trailer ID，不可复现；
   要做这条不变量得先定义「内容等价」（例如解包后的 XML/页数与文本），本单没做。
3. **术语替换与人工改写并发时的顺序**。`test_stale_preview_and_undo_do_not_overwrite_later_edits`
   覆盖了「预览过期」，但两个进程/两个写者同时到达时没有用例。

## 8 怎么跑

```bash
# 本单新增的四条
venv/bin/python -m pytest tests/invariants_guard_test.py -q

# 清单里点名的已有用例（示例，按需替换文件）
venv/bin/python -m pytest tests/state_journal_test.py tests/human_edit_context_test.py \
    tests/term_revision_test.py tests/terminology_replacement_test.py \
    tests/runtime_pause_test.py tests/task_identity_test.py \
    tests/delivery_snapshot_test.py tests/error_redaction_test.py -q
```

B-131（#725）的 `tests/state_journal_statemachine_test.py` 合入后，INV-J5 的守卫侧与
INV-J8 才在 main 上可跑；在那之前清单里标「待合」。

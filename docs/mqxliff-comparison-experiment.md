# MQXLIFF 标准 XLIFF 对照实验 · 状态报告（#146 AC1）

- 日期：2026-12-12
- Worker：T
- 基线：`origin/main` = `f7243c91`（2026-12-12 08:11 +0300）
- Issue：[#146](https://github.com/xueyang-dev/Folith/issues/146) · 里程碑：v0.8.7 · 专业 CAT 互操作与迁移
- 配套矩阵：[docs/mqxliff-gate-a-compatibility-matrix.md](mqxliff-gate-a-compatibility-matrix.md) §5
- 平台：darwin + offscreen。**没有 memoQ 桌面客户端；本报告不含 memoQ 回读结果。**

## 0. 结论（三选一）

**选项 3：对照样本/回读环境不足，暂无法判定；缺口已记录。**

具体地说：

- MQXLIFF 自身的 Gate A 样本（5 份 MIT 真实导出 + 合成样本）是够的；
- 但 §5 要求的**同一源文档的 memoQ 标准 XLIFF 导出**不存在，仓库也没有 memoQ 客户端；
- 因此不能选「标准 XLIFF 路径覆盖 memoQ 交换」，也不能选「需要方言层」；这两个结论都必须有 memoQ 回读证据；
- 按 #146 验收标准，第三个结论是合法结论。本报告把它记录下来，并列出补证据的具体步骤。

本报告**不改变**支持口径：`docs/memoq-support-boundary.md` 仍写「未经 memoQ 桌面客户端实机回读验证」。在拿到回读证据前，不得对外说「已通过 memoQ 验证」或「完整支持 memoQ」。

## 1. AC1 要求什么

#146 验收项 1：

> 兼容性矩阵加上对照实验报告都进 `docs/`，附三选一结论与证据：
> 「标准 XLIFF 路径覆盖 memoQ 交换」/「需要方言层（列出范围）」/「样本不足，暂时无法判定（记录缺口）」。

矩阵已经存在（PR #213）。缺的是**对照实验报告**，以及矩阵里过期的「被 #144 前置阻塞」结论。

## 2. 已经具备什么

| 能力 | 证据 |
| --- | --- |
| MQ 兼容性矩阵（P/M/R 三分类、样本来源、授权、SHA-256、推断标注） | `docs/mqxliff-gate-a-compatibility-matrix.md` §1–§3；PR #213 |
| 承载实验的 XLIFF 1.2 往返 | `folith/interop/xliff_roundtrip.py`；PR #787（核心）、#801（导入/导出接线）。XLIFF 2.0 仍是显式拒绝（`:566-573`），不影响 1.2 对照实验 |
| MQ 方言层（受样本集限制） | Slice A #811、Slice B #815、Slice C #840；`docs/memoq-support-boundary.md` |
| 5 份 MIT 样本上的 no-op/改译门禁、重导入 identity/state | `tests/mqxliff_roundtrip_slice_a_test.py`（9 条）、`tests/mqxliff_roundtrip_slice_b_test.py`（11 条）、`tests/mqxliff_fixture_audit_test.py`（2 条）、`tests/p36_ui_export_spot_test.py`（10 条） |
| 支持边界独立成文 | `docs/memoq-support-boundary.md`；`docs/v0.9.0-acceptance/support-boundary.md` MQ 一节 |

本轮只读复跑（2026-12-12）：

```text
QT_QPA_PLATFORM=offscreen venv/bin/python -m pytest -p no:cacheprovider -q --tb=line -ra \
  tests/mqxliff_roundtrip_slice_a_test.py tests/mqxliff_roundtrip_slice_b_test.py
# 20 passed（含在 174 passed 合并进程内）

QT_QPA_PLATFORM=offscreen FOLITH_QT_NONINTERACTIVE=1 venv/bin/python -m pytest \
  -p no:cacheprovider -q --tb=line -ra tests/p36_ui_export_spot_test.py
# 10 passed（含在 20 passed 合并进程内）
```

`tests/mqxliff_fixture_audit_test.py` 的 2 条本轮没有另起进程重跑；gate-2 的历史记录是 32 passed（9+11+2+10）。

## 3. 缺什么（为什么不能判定）

1. **memoQ 导出的标准 XLIFF 对照样本。**
   矩阵 §1 已记录这个局限：现有 5 份是 MQXLIFF，没有同一源文档在 memoQ 中「另存为标准 XLIFF」的对照件。没有它，就无法回答「memoQ 自己的标准 XLIFF 导出能不能承载同样的段状态/预览/上下文」。
2. **memoQ 桌面客户端回读。**
   §5 第 3 步要求把两路导出都在 memoQ 中重新导入，验证段状态、预览、上下文、锁定段表现，并记录 memoQ 版本。仓库没有任何 memoQ 版本记录或回读结果；`docs/v0.9.0-acceptance/gate-2-cat-roundtrip.md:88` 与 `docs/memoq-support-boundary.md:9-11` 都明确写了「未经 memoQ 实机回读」。
3. **实验产物目录。**
   §5 第 5 步要求把样本、diff、memoQ 截图或导出对照放进 `verification/issue-146-对照实验/`。当前仓库没有该目录，也没有产物；在没有真实回读前不应先造一个空目录冒充。

## 4. 替代实验能做到/不能做到什么

矩阵 §5 允许在拿不到 memoQ 时用「样本库 MQXLIFF + 手工剥离 `mq:` 层的等价标准 XLIFF」替代，但要求**显式记录替代方案的局限**。

- **能证明**：剥离后的标准 XLIFF 在 Folith 里能解析、能 no-op 往返、能改译写回；即 Folith 侧的 1.2 适配器不依赖 `mq:` 扩展。
- **不能证明**：memoQ 是否接受这份标准 XLIFF 回导。`mq:docinformation`、`mq:commitinfos`、`mq:historical-unit`、双份注释等 memoQ 元数据一旦被剥离，回读时是否丢失上下文/预览/历史，只有 memoQ 能回答。
- 因此替代实验最多产出 Folith 侧证据，**不能支撑选项 1 或选项 2**。本报告不把它冒充成对照实验结论。

## 5. 下一步（需要用户/真机）

1. 在 memoQ（记录版本）中打开同一源文档，分别导出：
   - `sample.mqxliff`（MQXLIFF）；
   - `sample.standard.xlf`（标准 XLIFF，memoQ 的普通 XLIFF 导出）。
2. 两路各走 Folith 1.2 往返：no-op 与改译，记录 `structural_diff` / `verify_roundtrip_xliff` 结果。
3. 两路分别重新导入 memoQ，验证段状态、预览、上下文、锁定段，并截图/导出对照。
4. 产物入 `verification/issue-146-对照实验/`；在本报告补「结果」节，并把结论文档更新为选项 1 或选项 2。
5. 只有完成第 3 步后，才允许改 `docs/memoq-support-boundary.md` 的「未经 memoQ 实机验证」表述。

## 6. 与其他文档的关系

- 矩阵 §5 的历史文字保留；本报告是它的 2026-12-12 状态与 AC1 交付物。
- `docs/v0.9.0-acceptance/support-boundary.md` 的 MQ 一节继续有效：对照实验仍是缺口，不得把本报告读成「已判定」。
- `docs/v0.9.0-acceptance/gate-2-cat-roundtrip.md` 的 MQ 计数（32 passed）继续有效；本报告不新增通过数。

## 7. 本次没有做的事

- 没有 memoQ 客户端，没有回读；
- 没有伪造标准 XLIFF 对照样本；
- 没有选「标准路径覆盖」或「需方言层」；
- 没有改产品代码、没有改支持边界口径。

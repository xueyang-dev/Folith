# v0.9.0 验收记录（#153）· Gates 1–4 自动化证据

基线：`ba6055e09d6775951e5538beec0a70e5284078ea`（`ba6055e0`）。
分支：`docs/0.8.7-153-gates-1-4-evidence`。
实跑日：2026-12-08（UTC）；XLIFF 2.0 一节另有 2026-12-12 的 Q-2 实跑。平台：`sys.platform == darwin`，`QT_QPA_PLATFORM=offscreen`。
解释器：仓库 `venv` 的 Python 3.11.3，pytest 8.4.2。

本目录只记录这次自动化实跑。它**不是**发布许可，也**不能**关闭 [#153](https://github.com/xueyang-dev/Folith/issues/153)。Gate 5 与 Gate 6 没有做。Gate 3 的专业译员真人走查也没有做。README 与发行说明没有按支持边界改写（那一步要维护者确认后另做）。

命令一律写成仓库相对形式。实跑时解释器就是该 venv；文档不写本机家目录绝对路径。每个 pytest 都加了 `-p no:cacheprovider`，只是不写缓存，**不改断言、不改阈值、不改夹具**。警告（Swig `DeprecationWarning`、PySide `clicked()` 的 `RuntimeWarning`）不是通过，也不是失败；下面不粘贴带路径的警告栈。

## Gates 1–6

| Gate | 本单状态 | 记录 |
| --- | --- | --- |
| 1 Asset Migration | **自动化已实跑于 `ba6055e0`，通过**（38 passed / 0 skipped） | [gate-1-asset-migration.md](gate-1-asset-migration.md) |
| 2 CAT Round Trip | **自动化已实跑于 `ba6055e0`，按格式分开计**。XLIFF 1.2、SDLXLIFF、MQXLIFF 的点名用例通过。XLIFF 2.0 自 2026-12-12（Q-2）起是**合成夹具上的受限往返**，不是完整支持，也未经 CAT 回读 | [gate-2-cat-roundtrip.md](gate-2-cat-roundtrip.md) |
| 3 Editing & Review | **自动化已实跑于 `ba6055e0`，通过**（169 passed / 0 skipped）。issue 要求的「一名专业译员（或按专业流程操作的维护者）完成一份真实双语任务」**未做** | [gate-3-editing-review.md](gate-3-editing-review.md) |
| 4 Data Integrity | **自动化已实跑于 `ba6055e0`**：87 passed / 20 skipped。20 条跳过全是非 Windows 上的 Windows 重复用例。INV-T5 / INV-L5 / INV-E6 在 `docs/invariants.md` 仍标「缺」 | [gate-4-data-integrity.md](gate-4-data-integrity.md) |
| 5 Cross-platform Reliability | **未验 / 待实机与人工执行**。本次是 darwin + offscreen，不能冒充真实 Windows 客户端或真实 macOS 原生客户端 | — |
| 6 Professional User Acceptance | **未验 / 待实机与人工执行**。三类试验都没有数据：① 独立译员直接交付 DOCX；② Trados 双语交换（SDLXLIFF 或已验证的 XLIFF 路径）；③ memoQ 双语交换（或已验证的兼容格式）。交付成功率、操作效率、迁移阻塞、人工修订成本都没有 | — |

**#153 保持开放。** 验收标准里 Gate 5 的双平台实机档案、Gate 6 的三类试验四项数据、以及支持边界经维护者确认并与 README / 发行说明逐句对齐，这一单都没有完成。任一 Gate 未完成都挡住发布；这里不放宽门槛。

## 数字从哪来

逐文件命令（Gate 1–4 全部退出码 0）：

```text
QT_QPA_PLATFORM=offscreen venv/bin/python -m pytest -p no:cacheprovider -q --tb=line -ra <文件或节点>
```

另外各有一次**同文件集合**的合并实跑，合计与逐文件相加一致：

| 集合 | 合并实跑 | 逐文件相加 |
| --- | --- | --- |
| Gate 1 两个文件 | 38 passed，1.38s | 36 + 2 = 38 passed，0 skipped |
| Gate 2 · XLIFF 1.2 四个文件 | 68 passed，7.25s，12 warnings | 13 + 28 + 17 + 10 = 68 passed，0 skipped |
| Gate 2 · SDLXLIFF 三个文件 | 29 passed，1.27s，5 warnings | 9 + 17 + 3 = 29 passed，0 skipped |
| Gate 2 · MQXLIFF 四个文件 | 无单独合并进程（避免和 XLIFF 2.0 混计） | 9 + 11 + 2 + 10 = 32 passed，0 skipped |
| Gate 2 · XLIFF 2.0 | 2026-12-12 Q-3：34 passed，64 deselected，0.99s（`f7243c91` + r1） | 同左。合成夹具上的受限往返，未经 Trados/memoQ 回读 |
| Gate 3 八个文件 | 169 passed，0 skipped，17 warnings，31.15s | 35+14+25+8+10+7+7+63 = 169 passed，0 skipped |
| Gate 4 六个文件 | 87 passed，20 skipped，5 warnings，40.37s | 4+36+9+14+18+6 = 87 passed；跳过 20 只在 `state_journal_test.py` |

没有 skipped 行的进程，跳过数记 0。警告条数只引用各次进程自己打印的数字，不把逐文件警告加总（pytest 会在一个进程里去重）。

## 支持边界

对外口径以 [support-boundary.md](support-boundary.md) 为准，并且只覆盖本基线已经能用测试或代码钉住的范围。没有 Trados Studio 实机回读，也没有 memoQ 实机回读。

## 本单没有做的事

- 没有改产品代码、测试代码或行数阈值。
- 没有跑 Gate 5，没有跑 Gate 6。
- 没有把 offscreen 结果写成原生客户端验收。
- 没有重跑 DOCX Contract / EPUB / PDF 原版式套件；这三份格式在支持边界里标明「本单未重测」。
- 没有生成图片，没有留下一次性脚本。

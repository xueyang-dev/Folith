# H-7 评估：Linux 2-shard 之后，要不要瘦 Python 矩阵

> **「本 PR 仅落地 Linux 2-shard 分片（零覆盖缩减）；Python 版本矩阵变更与 timeout 收紧均未执行，待用户批准后再另开 PR。」**

本文件只比较方案，不改矩阵、不改超时。分钟数若出现，都标明来自 `.loop/tickets/H-7.md`，不是这次在 CI 上重跑出来的。

## 1. 本单实际改了什么

- `scripts/run_regression.py` 增加 `--shard INDEX/TOTAL`（1-based）。不传时选择和执行与原来一致。
- 分片发生在 `-k` / `--only-from` 滤完文件之后、执行之前。pooled（非 `EXCLUSIVE`）和 `EXCLUSIVE` **各自**蛇形分配。排序权重：显式 `--split` 的文件在前，其次文件字节数降序，再文件名升序。
- 任意 `TOTAL >= 1`，`1..TOTAL` 各片是原文件集的精确划分：并集等于全集，两两交集为空；`EXCLUSIVE` 同样不遗漏、不重复，且每片文件数最多差 1。某一片刚好是 0 个文件时退出码为 0。
- `.github/workflows/full-regression.yml` 只给 `linux` 加了第二维 `shard: [1, 2]`。`python-version` 仍是 `["3.10", "3.11", "3.12"]`。每个 linux 单元仍是 `-j 4`，`--split`、`--deselect-from`、`--tsv` 都没动，只多了 `--shard ${{ matrix.shard }}/2`。
- `timeout-minutes: 90` 保持 90。工单里「稳定后收回 45 分钟」没有做。
- 失败 artifact 改名为 `regression-python-${{ matrix.python-version }}-shard-${{ matrix.shard }}`，避免两片上传同名 artifact。
- 状态机样本量只在 `matrix.python-version == '3.11' && matrix.shard == 1` 时写一次 summary。
- `paths-ignore`、`concurrency`、`schedule`、`workflow_call`、`flaky-watch`、`windows`、`windows-parallel`、`shared-qt-macos`、`package`、`gate` 的契约没改。`gate` 仍 `needs: [linux, windows, shared-qt-macos, package]`。GitHub Actions 把一个矩阵作业视为成功，当且仅当全部单元成功，所以 6 个 linux 单元（3 个版本 × 2 片）都要绿。
- `release-validation.yml` 没有改。它用 `uses: ./.github/workflows/full-regression.yml` 调用本 workflow，发布候选会自动变成同样的 6 个 linux 单元，不需要在调用方再写一遍分片。
- 没有删测试，没有放宽 flaky 名单，没有改四个巨型文件。

## 2. 桌面打包和全量回归现在绑哪个 Python

这些都是仓库里现有的配置，不是建议。

| 位置 | Python |
|---|---|
| `pyproject.toml` `requires-python` | `>=3.10`（声明的下限，不是「只测 3.10」） |
| `release-validation.yml` 的 macOS 候选、Windows 候选、frozen rounds | `3.11` |
| `full-regression.yml` 的 `windows` 与手动的 `windows-parallel` | `3.11` |
| `shared-qt.yml`、`package-smoke.yml` | `3.11` |
| `full-regression.yml` 的 `linux` | `3.10`、`3.11`、`3.12` 各跑全套（本单之后是每个版本两片，并集仍是全套） |
| `pr-checks.yml` | 全树编译用 `3.10`；Linux PR 档作业名和 `linux-test-env` 的默认值是 `3.11`（本单不改 PR 档） |

因此「桌面打包实际绑定的解释器」是 **3.11**。3.10 是声明的下限，3.12 是目前全量矩阵里的上沿。Windows 全量和 macOS Qt 并不跟着 linux 的 3.10/3.12 走。

## 3. 这次 2-shard 的文件与字节（不是 CI 分钟）

口径：本提交工作树上的 `tests/*_test.py`，用 `Path.stat().st_size` 当权重，`splits` 与 linux 作业相同（`qt_client_window_test.py=4`、`qt_theme_follow_system_test.py=3`），`exclusive` 用脚本里的 `EXCLUSIVE`。这是静态划分，**没有**新的 CI 墙钟。

工单里的 539 个文件是 2026-12-05 的记录。这里是 544 个：含本单新增的 `tests/run_regression_shard_test.py`。两边不要当成同一次计数。

| 片 | 文件数 | 字节 | 其中 pooled | 其中 EXCLUSIVE |
|---|---:|---:|---:|---|
| 1/2 | 272 | 3,764,026 | 269 个，3,685,223 字节 | 3 个，78,803 字节 |
| 2/2 | 272 | 3,530,718 | 268 个，3,482,322 字节 | 4 个，48,396 字节 |
| 合计 | 544 | 7,294,744 | 537 | 7 |

- 文件数比：272 / 272 = 1。字节数比：3,764,026 / 3,530,718 ≈ **1.066**（单测上限是 1.25）。
- EXCLUSIVE 每片最多差 1 个：3 与 4。
  - 片 1：`pdf_pipeline_performance_test.py`、`performance_boundaries_test.py`、`red_team_acceptance_test.py`
  - 片 2：`desktop_single_instance_test.py`、`performance_trace_test.py`、`replay_latency_gateway_test.py`、`web_ui_hotpath_test.py`
- `EXCLUSIVE` 集合里还有 `app_boot_test.py`，当前 `tests/*_test.py` 里没有这个文件，所以实际参与划分的独占文件是 7 个，不是 8 个。这是分片之前就如此，本单没有改这个集合。
- 两个显式切分的慢文件落在不同片：`qt_client_window_test.py`（234,418 字节）在片 1，`qt_theme_follow_system_test.py`（12,266 字节）在片 2。

每个 Python 版本仍然跑完全部 544 个文件，只是拆成两个作业。三版本合起来仍是三套全量，不是一套半。

分片省的是**单作业墙钟**，不是总 CPU。checkout、装依赖、`py_compile`、UI catalog 会在 6 个 linux 单元里各做一次（以前是 3 次）。这些步骤相对全量测试很短，但是重复成本，不该算成「测试量减半」。

## 4. 历史分钟数（只引用工单，不当成新测量）

来源：`.loop/tickets/H-7.md`。

- 2026-12-05：Linux 全量回归，当时 539 个测试文件，单作业约 31–60+ 分钟，当天 4 次撞上当时的 60 分钟上限。
- 同日止损：超时上限临时放宽到 90 分钟。本单把这个 90 留着。
- 工单目标：2 片并行，每片约 20 分钟；分片在 CI 上跑稳之后，再把 timeout 收回 45 分钟。

**20 分钟和 45 分钟都还不是实测。** 本单没有新的 Actions 运行记录，不能把目标写成结果。

## 5. 三种覆盖，利弊对照

下面「文件覆盖」指一个解释器上有多少 `tests/*_test.py` 会在该事件里被跑到。2-shard 的并集是 100%，不是每片 100%。

| | A. 三版本全量（本单，已落地） | B. 每次只对 3.11 全量；3.10/3.12 改到 nightly 全量 | C. 3.11 全量；3.10/3.12 每次只跑非 Qt 核心子集 |
|---|---|---|---|
| push 上 3.10 | 100% 文件 | 0%，要等 schedule | 只有子集。本单不规定子集名单 |
| push 上 3.11 | 100% 文件 | 100% 文件 | 100% 文件 |
| push 上 3.12 | 100% 文件 | 0%，要等 schedule | 只有子集 |
| 与桌面打包一致的解释器 | 3.11 全量，另加上下限 | 只保证 3.11 | 3.11 全量；上下限只覆盖子集 |
| linux 作业数（push） | 6 | 2 | 2 个全量 + 2 个子集作业（子集本身没有耗时数据） |
| 单作业墙钟 | 未重测。文件数约一半，字节比约 1.066 | 3.11 的单片与 A 相同；少掉 4 个作业，队列更短 | 取决于子集有多大。没有名单就没有数字 |
| 总测试执行量 | 与分片前相同：三套全量 | 约为 A 的 1/3（只剩 3.11） | 介于 A 和 B 之间，由子集决定 |
| 发布候选 | 仍是三版本全套（复用同一 workflow） | 见下方耦合 | 见下方耦合 |

### 方案 A 的好处和代价

好处：3.10 是 `requires-python` 的下限，3.12 是矩阵上沿，每次合入 main 和每次 Release Validation 都会在这两个解释器上跑完全部文件。版本差异（语法下限、标准库、依赖轮子）不会拖到晚上才看见。分片不减少这层覆盖。

代价：linux 单元从 3 个变成 6 个。单作业有望更短，但总的测试进程数不变，而且环境安装做了两次。timeout 仍是每片 90 分钟，所以一个慢片仍可能占满 90 分钟；只是不再用一个作业装下整套三小时风险。在没有新的 CI 记录之前，不能声称已经降到工单写的约 20 分钟。

### 方案 B 的好处和代价

好处：push 的 linux 全量从 6 个作业收到 2 个，反馈面缩小到桌面实际打包的 3.11。3.10/3.12 若改成已有的 `schedule`（`10 3 * * *`）全量，每晚仍有一次完整信号。

代价：一个工作日里合进去的 3.10/3.12 回归，要到夜里才全量暴露；中间的 main 可以已经叠了多个提交。这不是「少跑几个慢文件」，是这两个解释器在 push 上覆盖变成 0。

耦合：`full-regression.yml` 同时服务 push、nightly `schedule` 和 Release Validation 的 `workflow_call`。如果只把矩阵改成 `["3.11"]`，**发布候选也会不再跑 3.10/3.12**，不只是 push。要做成「push 只留 3.11、nightly 和发版仍跑三版本」，矩阵必须按 `github.event_name` 分支，而不是删掉两个版本。本单没有做这个分支。

### 方案 C 的好处和代价

好处：下限和上沿每次 push 仍有信号，又不必为 Qt/UI 在三个解释器上各付一整套。3.11 继续扛桌面打包那条全量。

代价：子集边界要有人维护。不少测试文件名字不像 Qt，import 链却进 PySide。边界一旦漏，3.10/3.12 上的失败模式就不再有 push 级证据。覆盖从「全套」变成「名单里的文件」，和本单的零缩减相反。在名单和它的字节数写出来之前，没有可比较的耗时。

## 6. 建议先不要在这一单里做的两件事

1. **不要现在把 timeout 收到 45 或 60。** 分片还没有在 Actions 上留下两片各自的墙钟。90 是 2026-12-05 的止损值，等两片都稳定低于目标之后再另开 PR 收回。工单写的收回目标是 45 分钟。
2. **不要现在改 `python-version`。** 若之后批准方案 B，应明确 nightly 和 `workflow_call`（发布候选）是否仍跑 3.10/3.12。默默把矩阵收成 3.11 会连发版门禁一起收掉。方案 C 需要先有一份可审查的子集，而不是在分片 PR 里顺手加 `-k`。

Windows 全量、macOS shared Qt、package smoke 本来就是 3.11。瘦 linux 的 3.10/3.12 不会缩短这三路。

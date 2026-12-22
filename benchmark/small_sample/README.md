# Offline small-sample Bench（#467 最小一片）

固定 20 段的离线小样：**不调用真实模型、不联网、不读写真实数据目录**。
它读取 `sample.json` 里的合成原文与回放译文，拼成任务状态的形状，交给
`eval/metrics` 里已有的指标函数（术语一致性 / QA 密度 / 流程）以及 #466 的
离线指标（术语遵守率 / 跨章译名一致 / 标签与格式完整 / 费用与耗时），输出稳定 JSON。

## 在 PR 中查看报告

每个 PR 都会在 PR Fast Checks 的文档测试或 Linux 测试中运行一次小样。
打开 `Offline Bench (20 segments)` 步骤即可查看完整 JSON。样本校验或执行失败会使
检查失败。指标值仅供查看，不设质量阈值。

## 用法

```bash
# 仓库根目录；venv 为项目环境
venv/bin/python benchmark/small_sample/run.py
venv/bin/python benchmark/small_sample/run.py --json-out bench-report.json
venv/bin/python benchmark/small_sample/run.py --repeat-runs 2
venv/bin/python benchmark/small_sample/run.py --suite entity_consistency
venv/bin/python -m folith.cli bench --suite smoke --json --repeat-runs 2
venv/bin/python -m folith.cli bench --suite entity_consistency --json
```

默认 `--suite smoke` 仍使用原来的 20 段 `sample.json`（`small-sample-467-v1`），
字段和数值保持兼容。`--suite entity_consistency` 使用单独的固定 12 段样本
`entity_consistency_sample.json`（`entity-consistency-479-v1`）：含锁定术语冲突
（禁用译名 / 源文泄漏）和 `EntityRegistry` 实体译名冲突（`Mara`、`Crown`），
全部可经既有 `consistency_repair` 预览回修；不调用模型、不读写任务目录。

输出字段：

- `schema_version`：报告结构版本（当前 `1`）；
- `sample_id` / `sample_sha256`：固定样本身份；哈希对解析后的样本做规范化 JSON
  （键排序、无空白）后取 SHA-256，改格式不改哈希，改内容会变；
- `segment_count` / `max_segments`：当前段数与上限（20）；
- `target_lang`：样本的目标语言（必须是非空字符串）；
- `mode`：`offline-replay`；
- `metrics`：
  - `terminology`、`qa`、`workflow`：直接来自现有 `eval/metrics` 计算；
  - `term_adherence`：逐条 locked 术语出现次数（translate 首选/禁用 + preserve
    原样保留）的遵守率、失败项与按术语明细；
  - `cross_chapter_consistency`：按段落的可选 `chapter` 分组，比较跨章 locked
    术语的观察译名形式（如首选/禁用/原样保留），报告多章术语的一致率与明细；
    非首选/禁用/保留原形的未知译文保留实际 target（`other:<target>`），同一段同时
    命中多个已知形式归为 `mixed:...`；未知与 mixed 形式均不判为一致；
    没有 `chapter` 时只按单章处理，不声称跨章结果；
  - `entity_consistency`：按 `EntityRegistry` 归一化后的实体记录，统计原文命中段
    是否使用首选译名且未混入其他已知变体（`adherence_rate`），并给出跨章实体
    一致率（`consistency_rate`）、现有 `consistency.findings` 的冲突实体数及按实体
    明细；无实体注册表时计数为 0、比率为 `null`；
  - `format_integrity`：逐段比较内联标记（`<b>` 等）、模板占位符
    （`{name}`/`{{name}}`/`%s`/`⟦1⟧`）和硬换行是否完整；
  - `cost`：离线回放不调用 provider，`provider_calls=0`、观察费用为 0，
    `currency=null` 且 `pricing_available=false`；同时给出基于
    `folith.usage.estimate_text_tokens` 的字符估算 token（明确标注估算，不是账单）。
  - `time`：默认报告保持确定性，`measured=false` 且 `elapsed_ms=null`；只有加
    `--repeat-runs N`（N≥2）才在本机测量本地回放耗时。脚本与
    `folith bench --suite smoke --json --repeat-runs N` 都可用；
- `suite`：当前套件名（`smoke` / `entity_consistency`）；
- `repair_comparison`（`entity_consistency` 套件，或样本含 `entity_registry` 时）：
  同一固定样本的离线修复前后对照。`before` 为回放原文/回放译文；`after` 仅把既有
  `consistency_repair.suggestions` 的 `changes` 行在内存中应用并重算 findings；
  `repair` 记录建议数、按类型计数、实际改动段与保护/人工行数；`delta` 给出术语
  遵守率、实体遵守率、跨章实体一致率与冲突总数的差值。全程不写任务目录、不调用
  模型。
- `--repeat-runs N`：计时前先做 1 次不计时的 warm-up（`warmup_runs=1`，排除首次
  懒加载 `core`/`eval` 的冷启动 import 成本），再同一配置连续运行 N 次；输出
  `noise_range`，记录每次热运行本地耗时、耗时 min/max/range、warm-up 次数，以及
  各确定性标量指标的 max-min 范围（质量/费用指标应为 0 范围）。默认 N=1 时不
  测量耗时，保持逐字节确定。`folith bench` 的 `--repeat-runs 0`/负数返回退出码 2
  的 `invalid_arguments` JSON 错误。

同一输入两次**默认**运行输出逐字节一致：报告不含时间戳、耗时、机器路径或随机 id；
输出固定为 UTF-8 + **LF** 换行（`--json-out` 显式 `newline="\n"`，stdout 直接写
UTF-8 字节，Windows 上也是 LF，不随平台变化）。`--repeat-runs N` 是显式的
噪声测量模式，报告会包含本机实测耗时/差异范围，因此不再承诺逐字节相同。

超过 20 段、畸形 `glossary` / `target_lang` / 段落字段会被拒绝；样本或写盘失败
（例如 `--json-out` 指向目录或父目录不存在）统一为**退出码 2 + stderr 说明、
stdout 为空**，不截断、不静默放行、不抛 traceback。`load_sample`、`build_report`
与 `replay_state` 都执行同一套校验。

## 实体一致性 suite（#479）

`entity_consistency_sample.json` 是固定合成样本，保持原 20 段 smoke 样本不变。
它包含 2 条术语冲突（`iGhetti` 禁用译名/源文泄漏、`monitoring plan` 禁用译名）与
2 条实体注册表冲突（`Mara`：`玛拉`/`马拉`，`Crown`：`皇冠出版社`/`皇冠`），覆盖
`ch1`/`ch2`/`ch3` 三章。运行 `--suite entity_consistency` 会在报告的
`repair_comparison` 中给出修复前后指标：本样本修复前术语遵守率 0.625、实体遵守率
0.4286、冲突 4 项；应用既有回修建议（7 段）后两项均为 1.0、冲突 0 项。这是离线
机制回归证据，不代表真实模型质量，也不替代真实书实测。

## 边界

- 样本是**合成小样**，指标数值只用于验证机制与回归，不代表真实模型质量；
  回放译文故意包含少量偏差（一个禁用译名、一个漏译数字、一个保留项未保留、
  一个未审校段、一个 TM 段），用来让各指标非零。
- 本片只覆盖「每个 PR 可跑的离线小样」。**全量 Bench（真实模型 / 更多样本）
  与发版证据（`docs/evidence/bench/`）及发版说明里的版本对比留给后续片**，
  不在本模块内实现。
- **外部指标/评委只留接口说明，不下载模型、不调 API、不执行**：
  `MetricX`（需参考译文的模型打分）、`CometKiwi`（无参考 QE 模型）和
  **跨家族 LLM 评委**（与译者不同模型家族的 MQM 错误跨度+严重度，并记录与
  人工 MQM 的段级一致）的接口契约见 `eval/metrics/external_judges.py`。它们
  需要下载模型或真实 API/人工标注，离线小样不实现、不调用，也不能用上述
  离线代理指标冒充。
- 不读真实数据目录：样本来自仓库内 JSON，报告默认写到 stdout 或 `--json-out`。

## 测试

```bash
QT_QPA_PLATFORM=offscreen FOLITH_SKIP_ONBOARDING=1 venv/bin/python -m pytest -q \
  tests/bench_offline_sample_test.py tests/bench_offline_metrics_test.py
```

覆盖：20 段固定样本、两次默认 CLI 运行逐字节一致（按字节比较且仅 LF）、
`--json-out` 显式 `newline="\n"`、stdout 字节/回退路径换行、现有三项指标数值、
样本哈希、21 段拒绝（含 `replay_state`）、畸形 glossary/target_lang/chapter 拒绝、
写盘失败受控退出码 2、无网络调用（临时替换 socket 入口）；以及
术语遵守率、跨章一致性、标签/占位符/换行完整、零 provider 费用与估算 token、
`--repeat-runs 2` 噪声范围和外部指标只读接口清单。

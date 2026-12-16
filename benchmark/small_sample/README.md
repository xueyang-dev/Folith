# Offline small-sample Bench（#467 最小一片）

固定 20 段的离线小样：**不调用真实模型、不联网、不读写真实数据目录**。
它读取 `sample.json` 里的合成原文与回放译文，拼成任务状态的形状，交给
`eval/metrics` 里已有的指标函数（术语一致性 / QA 密度 / 流程），输出稳定 JSON。

## 在 PR 中查看报告

每个 PR 都会在 PR Fast Checks 的文档测试或 Linux 测试中运行一次小样。
打开 `Offline Bench (20 segments)` 步骤即可查看完整 JSON。样本校验或执行失败会使
检查失败。指标值仅供查看，不设质量阈值。

## 用法

```bash
# 仓库根目录；venv 为项目环境
venv/bin/python benchmark/small_sample/run.py
venv/bin/python benchmark/small_sample/run.py --json-out /tmp/bench.json
```

输出字段：

- `schema_version`：报告结构版本（当前 `1`）；
- `sample_id` / `sample_sha256`：固定样本身份；哈希对解析后的样本做规范化 JSON
  （键排序、无空白）后取 SHA-256，改格式不改哈希，改内容会变；
- `segment_count` / `max_segments`：当前段数与上限（20）；
- `target_lang`：样本的目标语言（必须是非空字符串）；
- `mode`：`offline-replay`；
- `metrics`：`terminology`、`qa`、`workflow` 三块，直接来自现有
  `eval/metrics` 计算。

同一输入两次运行输出逐字节一致：报告不含时间戳、耗时、机器路径或随机 id；
输出固定为 UTF-8 + **LF** 换行（`--json-out` 显式 `newline="\n"`，stdout 直接写
UTF-8 字节，Windows 上也是 LF，不随平台变化）。

超过 20 段、畸形 `glossary` / `target_lang` / 段落字段会被拒绝；样本或写盘失败
（例如 `--json-out` 指向目录或父目录不存在）统一为**退出码 2 + stderr 说明、
stdout 为空**，不截断、不静默放行、不抛 traceback。`load_sample`、`build_report`
与 `replay_state` 都执行同一套校验。

## 边界

- 样本是**合成小样**，指标数值只用于验证机制与回归，不代表真实模型质量；
  回放译文故意包含少量偏差（一个禁用译名、一个漏译数字、一个保留项未保留、
  一个未审校段、一个 TM 段），用来让各指标非零。
- 本片只覆盖「每个 PR 可跑的离线小样」。**全量 Bench（真实模型 / 更多样本）
  与发版证据（`docs/evidence/bench/`）及发版说明里的版本对比留给后续片**，
  不在本模块内实现。
- 不读真实数据目录：样本来自仓库内 JSON，报告默认写到 stdout 或 `--json-out`。

## 测试

```bash
QT_QPA_PLATFORM=offscreen FOLITH_SKIP_ONBOARDING=1 venv/bin/python -m pytest -q \
  tests/bench_offline_sample_test.py
```

覆盖：20 段固定样本、两次 CLI 运行逐字节一致（按字节比较且仅 LF）、
`--json-out` 显式 `newline="\n"`、stdout 字节/回退路径换行、现有三项指标数值、
样本哈希、21 段拒绝（含 `replay_state`）、畸形 glossary/target_lang 拒绝、
写盘失败受控退出码 2、无网络调用（临时替换 socket 入口）。

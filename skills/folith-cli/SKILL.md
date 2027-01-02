---
name: folith-cli
description: 用 Folith 命令行翻译书稿、查看进度、恢复中断任务或导出工作稿和已有冻结版本；也说明如何让 AI Agent 通过 folith mcp serve 访问已授权的项目。适用于操作已安装的 Folith，不用于修改程序源码。
---

# 操作 Folith 翻译任务

将示例中的书稿路径、目标语言、已保存的连接名、JOB、快照版本和输出目录替换为本次任务的实际值。路径含空格时保留引号。用户指定数据目录时，每条命令都追加相同的 `--data-dir` 和目录路径。只通过 CLI 读写任务，不读写内部状态文件，不索取或打印密钥。

## 没有桌面端配置时初始化并新建连接

首次使用（空用户目录、没有预建数据目录）先运行 `folith init` 创建默认数据目录；它会保留已有连接和任务，不会覆盖文件。`doctor` 只读诊断，不会创建目录。

```sh
folith init --json
```

密钥只从环境变量读取；不要把密钥值写进命令参数，也不要打印或粘贴到对话里。`--api-key-env` 只接受环境变量名。自定义中转站或 Local Gateway 还需要 `--base-url`。

如果 Local Gateway / 本机代理会转发到云端模型（例如本机回环地址上的 magpie），创建连接时加 `--may-forward` 标记为「本机网关 · 转发到云端」。未加标记的本机回环端点也**不能**推断为不会外发：`online: false` 不再代表「书稿没有离开本机」；兼容字段 `online` 对可能外发的连接为真，但仍应结合 `egress` / `egress_note` 判断。

```sh
folith connections add --name "译者" --provider "OpenAI" --model "gpt-5" --api-key-env OPENAI_API_KEY --json
folith connections add --name "本机网关" --provider "Local Gateway" --model "gateway-model" --base-url "http://127.0.0.1:3425/v1" --may-forward --json
folith connections --json
```

## 先预览，再运行

```sh
folith run "./book.txt" --target "中文" --connection "译者" --dry-run --json
```

PDF 可用 `--pages` 只导入指定页码范围（含首尾，例如 69-163），任务会记录页码并可在 `folith show` 中看到：

```sh
folith run "./book.pdf" --pages 69-163 --target "中文" --connection "译者" --dry-run --json
```

扫描件可用 `--ocr-mode auto|force|off` 选择 OCR 时机（`auto` 自动判断，`force` 强制 OCR，`off` 只用文本层），用 `--ocr-engine auto|tesseract|paddle|online` 选择引擎（`online` 走视觉模型）。两者会写入任务配置并显示在预演计划的 `plan.ocr_mode` / `plan.ocr_engine`（文本输出也会显示 OCR 模式、引擎与语言）。`--source` 指定原文语言时，OCR 语言默认跟随该语言（例如 `--source English` 默认 `eng`）。无效值或本机不可用的引擎会以 `invalid_arguments` 说明可选值与原因；续跑沿用任务保存的 OCR 设置，重跑时不同的 OCR 选项按配置冲突处理（可用 `--reuse-existing` 或 `--new-task`）。

```sh
folith run "./scan.pdf" --source English --ocr-mode force --ocr-engine tesseract --target "中文" --connection "译者" --dry-run --json
folith run "./scan.pdf" --source English --ocr-mode force --ocr-engine tesseract --target "中文" --connection "译者" --json
```

检查 `plan` 中的目标语言、连接、外发判断、复用判定和配置差异：

- `resolution` 区分四种结果：`new`（新翻译）、`continue`（继续未完成任务）、`reuse`（复用已有结果）、`conflict`（配置冲突，需显式选择）。它列出 `existing_task`（历史任务的实际模型、预设、风格等）、`requested`、`differences`（历史与请求的逐项有效差异）、`will_call_model`（本次是否调用模型）、`source_job_id` / `preserved_job_id`。文本输出也会说明实际来源、差异以及本次是否调用模型。
- 同一内容/项目/目标语言已有任务且配置相同：`action=reuse`，不调用模型，零新调用。若已有任务是未完成状态：`action=continue`，调用模型继续未完成部分。切换模型/预设/风格等使 `differences` 非空且未显式选择时：`conflict_fields` 列出差异字段，`action=conflict`，正式运行会在调用模型前以退出码 2 返回 `config_conflict`；不会静默用新配置替换或重译旧结果。
- 用户明确要求复用旧结果时，加 `--reuse-existing`（即使配置不同也不调用模型，结果仍来自历史任务并在文本和 JSON 中披露差异）；用户明确要求保留旧任务、用新配置另建任务时，加 `--new-task`（旧任务的人工译文、锁定、快照与项目归属保持不变）。两个参数不能同时使用。
- `endpoint_local` 只表示地址是字面回环（`127.0.0.0/8`、`::1`、`localhost`）；主机名不会做 DNS 解析来放行，`Local Gateway` 名称本身也不使外部地址变成本机。
- `may_forward` 为真表示请求可能经本机端点转发到外部；`forwards_to_cloud` 表示连接已明确标记转发到云端。
- `egress` / `egress_note` 给出外发结论：`external`（外部地址）、`local_declared_forwarding`（已标记转发的本机网关）、`local_endpoint_unconfirmed`（本机端点但无法确认是否转发）、`unknown`。看到 `local_endpoint_unconfirmed` 或 `local_declared_forwarding` 时，**不要**向用户报告「书稿没有发到外部服务」或「不会外发」；只能说明这是本机端点、是否转发未确认/已标记转发。`online: false` 不能作为不会外发的证据，兼容字段 `online` 对可能外发的连接为真。
- `roles` 按角色披露 `translation`（翻译）、`reviewer`（审校）、`auxiliary`（辅助）、`vision`（视觉/OCR）的 `enabled`/`condition`（启用条件）、`provider`、`model`（实际模型及连接/模型覆盖值）、`base_url`（脱敏目标）、`source`（配置来源）、`online`/`network_required` 与 `egress`；`enabled_roles`、`online_roles` 列出当前任务实际启用/可能需要联网的角色。`blocked_roles` / `privacy_blocked_roles` 列出隐私模式下受阻的必需角色；`privacy_reason` 给出说明。被阻止的必需角色会以 `privacy_blocked` 退出码 3 结束，且不发起外部请求、不创建任务。
- 角色连接选择：`--connection` **只覆盖翻译角色**；审校/辅助/视觉 OCR 分别用 `--reviewer-connection`、`--auxiliary-connection`、`--vision-connection`（`--ocr-connection` 为别名）或桌面端已保存的角色连接/角色模型覆盖值。用参数换成别的连接时，使用该连接自己的模型。省略时沿用已保存的 `connection_roles` / `connection_models`；翻译、审校、辅助、视觉角色未单独选择审校/辅助/OCR 时按回退规则使用翻译连接，但未启用的条件角色（如普通文本任务的视觉/OCR、standard 的独立审校）不会误阻。
- `resume` 同样按当前保存的角色解析并核对隐私模式；`--connection` 等角色覆盖参数对恢复同样生效。
- 若 `privacy_blocked` 为真或 `resolution.action` 为 `conflict`，停下并向用户说明原因和 `differences`；不要静默用新模型或新预设重译旧结果。用户选择复用旧结果时用 `--reuse-existing`，选择另建任务时用 `--new-task`。若需要把书稿发往未经授权的服务，先停下说明。确认符合用户授权后再运行。

```sh
folith run "./book.txt" --target "中文" --connection "译者" --new-task --json
folith run "./book.txt" --target "中文" --connection "译者" --reuse-existing --json
folith run "./book.txt" --target "中文" --connection "译者" --json
```

记录返回的 `job_id`。查看 `resolution.action` 与 `resolution.existing_task`：`reuse` 表示沿用已有结果且未调用模型，`continue` 表示继续未完成任务。切换模型后复用旧结果时，要明确告诉用户译文来自历史任务的模型，而不是本次请求的新模型。分别捕获退出码、stdout 的 JSON 和 stderr 的进度信息。

需要逐行读取结构化进度时，在命令末尾加 `--events jsonl`；事件按 JSON Lines 写到 stderr，`type` 固定为 `started` / `stage` / `progress` / `waiting_human` / `usage` / `warning` / `finished`，stdout 仍然只有最终 JSON 对象。事件不含密钥、原文正文或本机绝对路径。

```sh
folith run "./book.txt" --target "中文" --connection "译者" --json --events jsonl
```

## 找回任务并继续

用户要求中断时向前台进程发送一次 Ctrl-C，等待保存进度。退出码 4 表示中断。丢失 ID 时列出任务，按文件名、项目和目标语言核对，多个候选无法区分时询问用户。

```sh
folith jobs --json
folith status JOB --json
folith show JOB --json
folith usage JOB --json
```

查看 `status`、`active`、`blocking_count` 和 `next_action`。任务仍在运行或返回 `job_busy` 时只查状态。仅在用户要继续且任务可恢复时执行以下命令。

```sh
folith resume JOB --connection "译者" --json
```

**退出码 3 时停止并告知用户。** 当 `error` 是对象时转述 `error.code`、原因和提示，提供 `error.next_command`。若返回的是任务结果，报告任务 ID、状态、阻塞数及 `next_action`，即使状态是 `completed` 也不能宣布可交付。将 `gui:` 开头的目标原样交给用户在桌面端处理。不要执行它、关闭隐私保护、代为确认译文、接受风险或冻结版本。

任务在桌面端或另一个进程运行时，只读等待它结束或需要人工确认。`--timeout` 超时退出码为 4，任务不会被停止：

```sh
folith wait JOB --until any --timeout 600 --json
```

需要按业务目标等待时使用 `--until translated`（翻译完成）、`--until reviewed`（审校完成或未启用审校）或 `--until deliverable`（已可冻结或已有当前冻结快照）。无法在无人处理的情况下达成目标时以退出码 3 返回 `reached=human`，读取 `reason_codes`、`deliverable_status` 和 `next_action` 并交给用户处理；不要代为接受风险或冻结交付：

```sh
folith wait JOB --until deliverable --timeout 600 --json
```

开始长任务前可检查数据目录、已保存连接、隐私模式和本地/线上 OCR 资源（不输出密钥、不联网）：

```sh
folith doctor --json
```

隐私模式对本机网关也按连接标记处理：带 `--may-forward` / `may_forward: true` 的本机回环连接按联网处理并被隐私模式拦截；未标记的本机回环端点虽仍可用于本地模型，但 `egress` 会报告为 `local_endpoint_unconfirmed`，不能宣称不会外发。桌面端与 CLI 使用同一套严格回环 + 显式转发标记规则。

`doctor --json` 的 `checks.privacy.roles` 与 `run --dry-run` 的 `plan.roles` 使用同一套角色解析；`blocked_roles`/`blocked` 会列出受阻角色（例如主连接本机、辅助连接远端且隐私模式开启时列出 `auxiliary`），条件性视觉/OCR 在未启用（非 PDF/未启用在线 OCR）时不误阻。文本、JSON、事件和错误均不包含 API 密钥或带凭据的 URL；只展示脱敏目标。

## 按用户指定的版本导出

先预览文件清单，检查 `conflicts`、`blockers`、`conditional_files`、`impossible_files` 及 `file_plan`/原因映射。遇到同名文件时保留原文件，改用新的输出目录。仅执行用户选择的那一组。工作稿预演在同一次校验下明确不可导出时退出 5，预演不会创建输出目录或改写任务/快照：

```sh
folith export JOB --working --output "./draft" --dry-run --json
folith export JOB --working --output "./draft" --json
```

工作稿可能含未确认译文，交付时明确标注为草稿。

冻结稿必须使用用户指定的已有快照版本，以下以第 2 版为例。版本缺失或退出码为 5 时说明原因，不能用工作稿替代。

```sh
folith export JOB --snapshot 2 --output "./v2" --dry-run --json
folith export JOB --snapshot 2 --output "./v2" --json
```

成功后根据实际导出结果中的 `frozen`、`snapshot_version` 和 `files` 报告版本及文件路径。

## 让 AI Agent 通过 MCP 访问项目（可选）

Folith 还提供一个默认关闭的 stdio MCP 服务（`folith mcp serve`），供 Claude Desktop、Cursor、Cherry Studio 等客户端在用户授权后读取项目和提交建议。只有用户明确要求接入时才处理；不要在用户不知情时开启，也不要替用户直接改客户端配置文件。

- 开关和权限都在桌面端 **设置 › CLI与MCP**：总开关打开即生效（不弹确认），项目勾选、「提交修改建议」、导出文件夹的改动也立即写入当前数据目录的 `mcp_access.json`。刚打开时默认一个项目都不勾、提交建议关、没有导出文件夹；没勾项目的 Agent 什么也读不到。
- 只授权用户明确允许的项目；系统工作区「未分类」不能授权。`submit_suggestions` 还要打开「提交修改建议」，提交的内容只进入待处理候选，不修改工作译文，锁定段、人工改过的段和基线过期段会被保护或拒绝。
- `export_review_copy` 需要用户先选好导出文件夹（不能是数据目录本身、其中或其上级，也不能是符号链接或不可写目录）；每次导出新建唯一子文件夹，不覆盖旧文件、不冻结交付、不改任务状态，返回文件清单不含绝对路径。
- 隐私模式开启时整页不可用、所有 MCP 调用都被拒绝；`mcp_access.json` 缺失、损坏或字段不合法时也按关闭处理。
- 三个客户端的配置都使用同一个 `mcpServers` JSON 片段（`command` 指向 Folith 程序的完整路径，`args` 为 `["mcp", "serve"]`；源码运行时为解释器完整路径加 `qt_client.py` 路径）。在设置页点「复制配置」只会写入剪贴板，由用户粘贴到客户端并重启；Folith 不会读写客户端自己的配置文件。
- 进入 `serve` 后 stdout 只输出 MCP JSON-RPC 消息，日志和错误走 stderr；stdin 关闭（EOF）后退出码 0。完整命令参数、协议版本（握手 `2025-11-25` 等与 `2026-07-28` 信封）、工具清单与参数上限（10 个工具：`list_projects`、`list_tasks`、`get_task_status`、`get_segments`、`get_findings`、`lookup_terms`、`search_memory`、`get_style_guide`、`export_review_copy`、`submit_suggestions`）见 `docs/agent-access.md`。
- 最近访问只记时间、客户端、工具、项目和任务 ID、条数、结果码等元数据，不记正文、查询词、路径或密钥；设置页默认显示最近 4 条，展开最多最近 100 条。

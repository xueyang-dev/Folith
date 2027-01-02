# AI Agent 访问（MCP）接入说明

Folith 通过标准输入/输出（stdio）提供一个可选的 MCP（Model Context Protocol）服务，让 Claude Desktop、Cursor、Cherry Studio 这类 AI Agent 客户端在本机读取你授权的项目，并按设置提交修改建议或导出审阅稿。

- 服务入口：`folith mcp serve`（源码运行时也可经由程序副本里的完整路径启动，见下文「复制配置」）。
- **默认关闭**：没有开启总开关、在隐私模式下或配置无效时，所有工具调用都会被拒绝；总开关已开但没有勾选项目时，`list_projects` / `list_tasks` 返回空列表（不泄露项目名或任务），针对具体项目或任务的工具调用仍会被 `project_denied` / `task_denied` 拒绝。
- **协议流与日志分开**：进入 `serve` 后 stdout 只输出 MCP JSON-RPC 消息（包括协议层的 JSON-RPC error 响应），进程日志、警告和诊断只走 stderr；stdin 关闭（EOF）时进程正常退出，退出码 0。
- **不改其他软件的配置文件**：设置页只把配置写到剪贴板，不会读写 Claude Desktop、Cursor、Cherry Studio 的配置；由你自行粘贴并重启客户端。
- **不提供网络端口**：服务仅通过客户端启动的本地子进程 stdio 通信；是否把读到的内容再发给模型服务，由那个 AI Agent 客户端按其自身规则处理。

## 1. 在设置里开启并划定范围

打开 Folith 的 **设置 › CLI与MCP**（位于「阅读」和「存储」之间）。

1. **允许 AI Agent 访问 Folith**：总开关。打开即生效并立即写入当前数据目录下的 `mcp_access.json`，不会弹确认框。说明写在开关下面：勾选项目里的原文和译文会交给这个 AI Agent，它可能发到自己的服务器；密钥、日志和没勾选的项目读不到。
2. 刚打开时默认值是：`project_ids` 为空（一个项目都不勾）、`allow_suggestions` 为关、没有导出文件夹。此时 **任何项目都读不到**。
3. **可以读取的项目**：勾选你允许 Agent 访问的项目（系统工作区「未分类」不在此列表，也不能授权）。每次勾选或取消都立即保存。项目超过 12 个时出现项目搜索框，列表在固定高度内滚动；搜索过滤后可见项目会重新排紧。
4. **可以做什么**：
   - **提交修改建议**：默认关。打开后 Agent 才能调用 `submit_suggestions`；建议只进入「待处理」，是否采纳由你在桌面端决定。
   - **导出审阅稿**：默认没有文件夹。选择文件夹后才能导出；选择一个合法文件夹后才可以调用 `export_review_copy`。导出文件夹不能是 Folith 数据目录本身、不能位于数据目录内，也不能是数据目录的上级（保存配置和导出时都会检查）；符号链接、不存在的路径、非文件夹或没有写入权限的位置会在导出时被拒绝。每次导出都会新建一个不覆盖旧文件的子文件夹，不会冻结交付快照，也不会改动当前任务状态和译文。
5. **接入**：选择 `Claude Desktop` / `Cursor` / `Cherry Studio`，点「复制配置」把该客户端需要的 MCP 配置 JSON 放进剪贴板，然后粘贴到对应客户端并重启它（三个客户端都使用相同的 `mcpServers` 片段，见第 2 节）。
6. **最近访问**：显示当前数据目录的访问记录（最近 4 条；不超过 4 条时不显示「查看全部」）。点「查看全部」最多展开最近 100 条，并在下方标明「只显示最近 100 条」。

### 保存与撤销行为

- 每次保存前页面会重新读取磁盘上的 `mcp_access.json` 再合并本次改动，不会用打开页面时的旧快照覆盖别处刚写入的字段。
- 如果旧的导出文件夹因为数据目录移动等原因已经不合法，而本次改的是总开关、项目勾选或「提交修改建议」，页面会清空旧导出路径再保存，并提示「导出文件夹已失效，请重新选择」；关闭开关、取消项目勾选等撤销动作都能保存成功。
- 如果本次是主动选择了一个不合法的导出文件夹，保存会被拒绝并保留旧配置，不会写入非法路径。
- 配置文件字段：`enabled`（布尔）、`project_ids`（已勾选项目 UUID 字符串数组）、`allow_suggestions`（布尔）、`export_dir`（导出文件夹路径字符串）。`mcp_access.json` 缺失、损坏、字段缺失或类型不对时按**全部关闭**处理；每次工具调用都会重新读取它，所以开关和勾选无需重启客户端就生效。

### 隐私模式

隐私模式（**设置 › 通用 › 零出境隐私模式**）打开时，「CLI与MCP」页会说明原因并提供返回「通用」的按钮。终端命令可以独立管理。MCP 总开关禁用，所有 MCP 调用都以 `privacy_mode` 拒绝；隐私模式状态文件损坏或不可读时也按拒绝处理。关闭隐私模式后需要重新检查页面中的访问设置。

## 2. 复制配置与三种客户端写法

在 **设置 › CLI与MCP › 接入** 里点「复制配置」得到的就是下面这个结构（由 Folith 填入当前程序的**完整路径**，不依赖 PATH）：

```json
{
  "mcpServers": {
    "folith": {
      "command": "/Applications/Folith.app/Contents/MacOS/Folith",
      "args": ["mcp", "serve"]
    }
  }
}
```

`command` 的取值随运行方式变化，界面复制出的 JSON 已经填好，直接粘贴即可：

| 运行方式 | 复制出的 `command` 与 `args` |
| --- | --- |
| 打包的 macOS App | `.../Folith.app/Contents/MacOS/Folith`，`args` 为 `["mcp", "serve"]` |
| 打包的 Windows 安装版（默认安装在 `%LOCALAPPDATA%\Programs\Folith`） | `...\bin\folith.exe`（控制台入口），`args` 为 `["mcp", "serve"]` |
| 源码运行 | 当前 Python 解释器完整路径，`args` 为 `[<仓库>/qt_client.py, "mcp", "serve"]` |

- macOS 上如果 Folith 还在下载目录或磁盘映像等临时位置运行，页面不会给出复制配置，而是提示先把 Folith 拖进「应用程序」文件夹再复制。
- 如果要指定另一个数据目录，在 `args` 末尾追加 `--data-dir` 和目录路径，例如 `["mcp", "serve", "--data-dir", "/path/to/data"]`。不传时按 CLI 相同规则解析数据目录（`FOLITH_DESKTOP_DATA_DIR` / `FOLITH_OUTPUT_DIR` / 默认数据目录）。
- Windows 路径在 JSON 里要写成双反斜杠（例如 `C:\\Users\\...\\bin\\folith.exe`）；界面的「复制配置」已经生成合法 JSON。

三种客户端都使用 MCP 的 stdio 配置：在客户端自己的 MCP JSON 配置里放入上面的 `mcpServers` 对象（如果已有其他服务器，把 `"folith"` 这一项合并进去，不要覆盖别人的配置），保存后完全退出并重启客户端。

- **Claude Desktop**：打开 `claude_desktop_config.json`（常见位置：macOS `~/Library/Application Support/Claude/claude_desktop_config.json`，Windows `%APPDATA%\Claude\claude_desktop_config.json`；具体路径以客户端版本为准），把 `"folith"` 加入顶层 `mcpServers`，保存后从菜单完全退出再启动。
- **Cursor**：在项目根目录的 `.cursor/mcp.json` 或用户级 MCP 配置（常见为 `~/.cursor/mcp.json`）中加入同样的 `mcpServers.folith`，保存后在 Cursor 中重新加载/重启 MCP 服务。项目级配置只对该项目生效。
- **Cherry Studio**：在 Cherry Studio 的 MCP 服务器设置/JSON 导入入口粘贴同样的 `mcpServers` 对象（界面名称和导入按钮随版本略有差异），保存并启用后重启客户端。

**注意**：上述路径和菜单位置只是常见写法；Folith 不会自动修改或探测这些客户端的配置文件，粘贴步骤必须由你手动完成。

## 3. 命令行用法与协议

### 3.1 启动命令

```sh
folith mcp serve [--data-dir DIR]
```

- `folith mcp serve`：启动 stdio MCP 服务。stdout 只输出一行一个 JSON-RPC 2.0 消息，所有日志/警告/错误只进 stderr。
- `folith mcp`（缺子命令）或 `folith mcp 其他词`：只显示用法/报错到 stderr，退出码 2。带 `--json` 时按 CLI 统一错误格式输出一个 JSON 对象（`schema_version: 1`、`command: "mcp"`、`error.code: "invalid_arguments"`、`hint`、`next_command`）。
- `--json` / `--events jsonl` 是 CLI 通用参数位置：进入 `serve` 后不会向 stdout 输出 CLI JSON 结果；`--events jsonl` 也只写 stderr。
- stdin 关闭（EOF）后等待正在执行的工具线程收尾并正常退出（退出码 0）；stdout 被对端关闭时也不会打印 traceback。
- 源码/测试也可以直接运行 `python -m folith.mcp [serve]`（与 CLI 共用同一入口）；打包后推荐使用设置页复制出的完整路径。

### 3.2 协议版本与握手

Folith MCP 同时支持两种协议时代，由连接上的**第一个请求**选择：

1. **传统握手时代**：`2024-11-05`、`2025-03-26`、`2025-06-18`、`2025-11-25`。
   - 先发送 `initialize`，`params.protocolVersion` 指定上述版本；不支持的版本会落到最新的握手版本 `2025-11-25`。
   - 响应包含 `protocolVersion`、`capabilities: {"tools": {}}`、`serverInfo`（`name: "Folith"`、`version` 为当前 Folith 版本）和 `instructions`。
   - 随后可发送 `notifications/initialized`（无响应）；再调用 `tools/list` / `tools/call`。
   - 这个连接保持握手时代，后续请求如果携带 2026-07-28 的 `_meta` 信封会得到 `-32600`。
2. **2026-07-28 时代（每请求 `_meta` 信封，无握手）**：
   - 每个请求的 `params._meta` 必须包含 `io.modelcontextprotocol/protocolVersion: "2026-07-28"`（字符串）和 `io.modelcontextprotocol/clientCapabilities`（对象）；`io.modelcontextprotocol/clientInfo` 可选。
   - 可直接发送 `server/discover`，返回 `supportedVersions: ["2026-07-28"]`、`resultType: "complete"`、`capabilities`、`serverInfo`（在 `_meta`）和 `instructions`。
   - `tools/list` / `tools/call` 的结果同样带 `resultType: "complete"` 和 `_meta` 服务器信息；`tools/list` 缓存提示为 300000 ms，`server/discover` 为 3600000 ms，`cacheScope: "private"`。

常见 JSON-RPC 错误码：`-32700` 解析错误、`-32600` 无效请求/协议混用、`-32601` 未知方法、`-32602` 无效参数或未知工具、`-32603` 内部错误、`-32022` 不支持的协议版本（`data.supported`/`data.requested` 给出支持与请求的版本）。

### 3.3 工具调用结果

`tools/call` 的 `result` 是 MCP 工具结果：

```json
{"content": [{"type": "text", "text": "{\"count\": 1, ...}"}], "isError": false}
```

- `isError: false` 时，`content[0].text` 是工具结果的 JSON 字符串（需要再 `JSON.parse` 一次）。
- 工具层面的拒绝或错误返回 `isError: true`，`content[0].text` 是 `{"ok":false,"error":{"code":"...","message":"..."}}`。访问被拒绝时不会带任何任务正文或其他数据。
- 常见错误码：`access_disabled`（总开关未开或配置无效）、`privacy_mode`（隐私模式开着）、`project_denied`（项目不存在或未授权）、`task_denied`（任务不存在或未授权）、`job_not_found`（任务 ID 不存在或无效）、`suggestions_disabled`（「提交修改建议」未开）、`export_disabled`（未设置导出文件夹）、`call_log_unavailable`（访问记录不可写时拒绝写入/导出类工具）、`invalid_arguments`（参数不合法）、`export_not_ready`（导出文件夹不可用或导出失败）等。
- 结果和错误在跨出 stdio 前会清理密钥、凭据 URL 和本机绝对路径（`data_dir` 等字段会被移除，路径值变为占位符）。

## 4. 工具清单（10 个）

表格里的「权限」都要求总开关已打开且项目已勾选；涉及任务的工具还要求任务所属项目已勾选。所有 `task_id` 参数同时接受别名 `job_id`，所有 `project_id` 参数同时接受别名 `project`；`query` 也接受别名 `keyword`。

| 工具 | 作用 | 参数（默认值与上限） | 权限/说明 |
| --- | --- | --- | --- |
| `list_projects` | 列出 Agent 可读的项目 | 无参数 | 只返回已勾选且真实存在的项目；未勾选项目不会计数也不会出现名字 |
| `list_tasks` | 列出允许项目的任务 | 可选 `project_id`（别名 `project`）、`status`、`limit`（1–500） | 不传 `limit` 返回全部；传了只截取前 N 条，返回 `jobs`、`count`、`total` |
| `get_task_status` | 读一个任务的紧凑状态 | `task_id`（别名 `job_id`，必填） | 返回阶段/进度、阻塞项、`reason_codes`、`next_action`、`available_actions`，不修改任务 |
| `get_segments` | 分页读任务段落 | `task_id`（必填）；`cursor` 或 `offset`；`limit`（别名 `page_size`，默认/最大 100）；可选 `fields`（逗号分隔或字符串列表）、`range`（0 起始半开区间 `A:B`） | 不传 `limit` 默认 100；超过 100 自动封顶；返回 `segments`、`count`、`total`、`offset`、`limit`、`has_more`、`next_cursor`、`next_page` 等翻页字段 |
| `get_findings` | 分页读任务审校问题 | `task_id`（必填）；`cursor` 或 `offset`；`limit`（默认/最大 100）；可选 `severity`（或 `severities`，`blocking` / `actionable` / `informational`，可用逗号分隔） | 只读，不改建议；返回 `findings`、`count`、`total` 与翻页字段 |
| `lookup_terms` | 查项目术语库/术语 | `project_id`（必填）；可选 `query`（别名 `keyword`）、`source_lang`、`target_lang`、`limit`（默认 100，最大 200） | 单次有上限，不提供整库导出；返回 `entries`/`terms` 与 `total`、`count`、`truncated` |
| `search_memory` | 查项目已审校翻译记忆 | `project_id`（必填）；可选 `query`（别名 `keyword`）、`direction`（`source` 默认 / `target` / `both`）、`sort`（`relevance` 默认 / `time`）、`source_lang`、`target_lang`、`limit`（默认/最大 500） | 与工作台同一检索引擎；单次有上限，不提供整库导出 |
| `get_style_guide` | 读项目结构化风格指南与已确认风格规则 | `project_id`（必填）；可选 `query`（别名 `keyword`）、`source_lang`、`target_lang`、`limit`（默认/最大 100） | 只读，单次有上限 |
| `export_review_copy` | 导出当前工作稿审阅副本 | `task_id`（必填）；**不接受任何路径参数** | 需已选合法导出文件夹；每次新建唯一子文件夹，不覆盖、不冻结、不改任务状态/译文；返回 `job_id`、`folder`（仅子文件夹名）、`frozen: false`、`count`、`files: [{name, size}]`（不含绝对路径） |
| `submit_suggestions` | 提交译法修改建议 | `task_id`（必填）；`suggestions`（必填，建议对象数组）或别名 `changes` / `content`；可选 `dry_run`（布尔，默认 `false`） | 需打开「提交修改建议」；只写入待处理候选，不修改工作译文；锁定段、人工改过的段、基线过期段会被保护或拒绝 |

### `submit_suggestions` 的建议对象

每条建议至少提供：

```json
{
  "segment_id": "seg-...-0001",
  "base_hash": "<当前译文的 SHA-256>",
  "target": "建议的新译文",
  "author": "my-agent"
}
```

可选 `rationale`、`source`、`base_source_hash`。`author` 不能冒用保留的人工署名（`user`、`human`、`用户`、`人工`、`译者`）。`dry_run: true` 只验证并返回 `would_create` 预览，不写入候选。提交结果包含 `created_count` / `accepted_count` / `rejected_count` / `duplicate_count` 及明细、`validation_status`、`blocking_count`、`can_deliver` 等字段；重复提交同一内容会按已有候选去重。

## 5. 访问记录与日志

- 记录文件：`<data_dir>/mcp_calls.jsonl`（轮转备份 `<data_dir>/mcp_calls.jsonl.1`；单文件上限 1,048,576 字节，写满时轮转到 `.1`）。访问记录使用跨进程文件锁，追加一行一个 JSON 对象。
- 每条记录只包含元数据：`schema_version`、`timestamp`（UTC ISO 时间）、`client_name`、`client_version`、`tool`、`project_id`、`task_id`、`count`、`result_code`。**不记录**工具参数、查询词、原文/译文正文、内容结果、路径或密钥；被拒绝和出错的调用也会记一条，`result_code` 为对应结果码（如 `access_disabled`、`project_denied`、`ok` 等）。
- 读取接口是 `folith.mcp.call_log.read_calls(data_dir, ...)`，支持按 `task_id` / `project_id` / `tool` 过滤、`limit` 和 `newest_first`；读取本身不写任何文件、不改任务状态。
- 设置页的「最近访问」用它显示：默认最近 4 条；不超过 4 条时不显示「查看全部」；展开后只取最近 100 条并提示「只显示最近 100 条」。
- 如果访问记录不可写（例如数据目录只读）：`export_review_copy` / `submit_suggestions` 这类写入/导出工具会在执行前被拒绝（`call_log_unavailable`），只读工具仍可工作，并在 stderr 报告本次未记录。

## 6. 验证范围

2026-12-24 用本机脚本按本页配置（设置页复制出的完整 `command` / `args`，临时数据目录、临时导出目录）启动 `folith mcp serve`：

- 传统握手用 `initialize`（`protocolVersion: "2025-11-25"`），协商结果为 **`2025-11-25`**，服务器版本 `Folith 0.9.0`；
- `tools/list` 返回全部 10 个工具；
- `lookup_terms` 查到自造项目的术语「harbour clock → 港口时钟」，`search_memory` 查到自造句子 “The harbour clock struck noon.” 的已审校记忆；
- `export_review_copy` 成功生成 1 个新的审阅副本子文件夹，返回 7 个文件清单；
- 另以 `2026-07-28` 的 `_meta` 信封调用 `server/discover`，返回 `supportedVersions: ["2026-07-28"]`。

**这是本机脚本验证，不是 Claude Desktop、Cursor、Cherry Studio 的真实客户端验收。** 三个客户端的菜单位置、配置文件路径和版本行为可能随版本变化，真实客户端的粘贴、重启和查询验收需在装有对应客户端的机器上另行完成。演示用项目「Harbour Notes」、术语和句子均为自造内容。

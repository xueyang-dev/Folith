<div align="center">

<img src="folith/resources/brand/folith-lockup.png" alt="Folith · 译页" width="640" />

# Make every creation global.

**让每一份创作走向世界。**

开源、AI 原生的长文档桌面翻译工作台。

理解全文、带着上下文翻译、由人掌控审校，可靠交付。

[**官方网站 (folith.de)**](https://folith.de/zh/) · [**下载 Folith**](https://github.com/xueyang-dev/Folith/releases/latest) · [快速上手](#-快速上手) · [观看演示](https://github.com/user-attachments/assets/0c04173e-7778-41c7-ad55-6ec6ae0ac2f9)

[![官方网站](https://img.shields.io/badge/Website-folith.de-0052fe)](https://folith.de/zh/) [![最新版本](https://img.shields.io/github/v/release/xueyang-dev/Folith?label=Release&color=0052fe)](https://github.com/xueyang-dev/Folith/releases/latest) ![Windows x64](https://img.shields.io/badge/Windows-x64-lightgrey) ![macOS 15.8.2+ Apple Silicon](https://img.shields.io/badge/macOS-15.8.2%2B%20Apple%20Silicon-lightgrey) <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-green" alt="MIT License"></a>

<a href="README.md">English</a> · <strong>简体中文</strong> · <a href="README.ru.md">Русский</a> · <a href="README.es.md">Español</a>

</div>

---

**为什么是 Folith？**

长文档翻译不只是逐句翻译。第二章出现的术语应与第九章保持一致，人工修改也不应被下一次模型调用覆盖。

| 理解全文 | 保持一致 | 保留掌控 |
| :--- | :--- | :--- |
| 译前建立全文上下文。 | 按项目复用术语和翻译记忆。 | 人工确认修改，交付过程可追溯。 |

Folith 将文档准备、模型辅助翻译、人工审校和交付连成持续的桌面工作流。当前从书籍、研究资料等长文档切入，未来希望服务更多内容类型的本地化。

> 英文是默认展示页；简体中文 README 仍是持续维护的编辑基准，版本有出入时以中文为准。

**Folith · 译页** 是一个面向书籍、白皮书、学术专著等长文档的桌面翻译工作台，开源、本地优先，支持 Windows 和 macOS。它把一份文档当作一项完整的工作来做：导入 PDF / DOCX / EPUB / TXT / Markdown（含扫描件）后，先通读全文、建立画像和术语表，再带着上下文分批翻译；独立审校逐段检查，由你逐条拍板；最后在交付门禁通过后，生成可追溯的交付包。

---

## 🎬 一分钟了解 Folith

https://github.com/user-attachments/assets/0c04173e-7778-41c7-ad55-6ec6ae0ac2f9

从导入、翻译、改译名、全书回修到交付，一分多钟走完一本书的流程。画面是 Folith 客户端的真实录屏，译的是公版书《傲慢与偏见》前五章，等待时间已剪去，不含真实用户文件。办公室画面是[译页翻译社](#译页翻译社可选视图)，属于可选视图。

---

## 🚀 安装

所有桌面安装包都可以从 [Folith 官网（folith.de）](https://folith.de/zh/) 或 [最新 Release](https://github.com/xueyang-dev/Folith/releases/latest) 页面下载，文件名里的 `<版本>` 是当时的版本号。Release 页同时提供 `SHA256SUMS.txt`，可以用来校验下载的文件；这只能确认文件完整、没被替换，不等同于签名。

### macOS 桌面客户端

下载 `Folith-Qt-<版本>-macos-arm64.dmg`，打开后把 Folith 拖进「应用程序」。

- 系统要求：macOS 15.8.2 或更高，Apple 芯片（M 系列）。不支持 Intel Mac。
- 安装包未签名、未公证，第一次会被系统拦下：先打开一次 Folith 并关掉提示，再到「系统设置 → 隐私与安全性」，滚动到「安全性」，点「仍要打开」（部分版本要先点「打开」），输入登录密码。该按钮约保留一小时。**不要**全局关闭 Gatekeeper。
- 已内置 Tesseract（英文、简体中文、阿拉伯文），不需要另装任何依赖。
- 校验（可选）：在终端运行 `shasum -a 256 Folith-Qt-<版本>-macos-arm64.dmg`，与 `SHA256SUMS.txt` 对比。
- 打开后在「设置」里添加模型连接，见下面的快速上手。

### Windows x64 桌面客户端

- **安装版（推荐）**：`Folith-Setup-<版本>-windows-x64.exe`。运行后选择安装目录，从开始菜单启动。只安装到当前用户，不需要管理员权限。卸载只移除应用；任务、术语、翻译记忆和设置保留在 `%LOCALAPPDATA%\Folith`。
- **便携版**：`Folith-Qt-<版本>-windows-x64.zip`。右键「全部解压缩」，保持解压后的 `Folith` 文件夹完整，运行 `Folith\Folith.exe`。不要在压缩包预览里直接运行。

不需要安装 Python、Git 或任何开发工具。已内置 Tesseract（英文、简体中文、阿拉伯文）；不包含 PaddleOCR 或 LibreOffice。主要目标平台是 Windows 11 x64；Windows 10 x64 为未验证的兼容目标，不提供 ARM64 版本。

Windows 构建未签名。首次运行可能看到 SmartScreen 提示：核对 SHA-256 后，选择「更多信息 → 仍要运行」。不要全局关闭 Windows 安全防护。

### 从源码运行（开发者）

```bash
git clone https://github.com/xueyang-dev/Folith.git
cd Folith
python -m pip install -e ".[gui]"
python -m folith.qt
```

需要 Python 3.10+。只用 CLI 时可安装 `python -m pip install -e .`（不带 PySide6）；桌面端需要 `gui` 可选依赖（`pip install -e ".[gui]"`），其中包含 PySide6。可选：另装 [Tesseract OCR](https://github.com/tesseract-ocr/tesseract)，用于给扫描页定位每一行的位置；没有 Tesseract 时，扫描页会完全交给视觉模型处理。

### Python 包（面向开发者）

PyPI 上有发行包 `foliothread`（代码模块名为 `folith`），但它**不是获取应用的推荐方式**：PyPI 上仍是带旧 Streamlit 界面的 0.6.0，没有随 GitHub Release 更新，那里的 `folith` 命令也不会启动桌面客户端。请使用上面的 macOS / Windows 安装包或源码运行。

---

## ⚡ 快速上手

1. **添加模型连接**：打开「设置」→「模型」，点「添加连接」，选择服务商、填入 API Key 和模型名，点「测试并保存」；测试通过后连接才会保存。
2. **导入文档**：在任务库点「导入」或直接拖入文件，支持 PDF / DOCX / EPUB / TXT / Markdown。
3. **选择模式**：在准备页选「快速」「标准」或「精细」，每张卡片上标有这份文档大约需要的调用次数和耗时。
4. **翻译并审校**：点「开始翻译」。翻译完成后在工作台逐段核对，再到「审校」页处理列出的问题。
5. **生成交付**：问题处理完、门禁通过后，在「交付」页点「生成交付」，得到译文、双语对照、术语表和交付清单；翻译记忆等其他格式可以在准备页勾选。生成后的版本不再改动，之后的修改会存成下一版。

---

## 🤖 命令行与 AI Agent

Folith 提供命令行（`folith`），AI Agent 或脚本可以直接替你启动和跟进翻译任务。命令行与桌面端共用同一个数据目录和已保存连接；遇到需要人来决定的事，会停下并说明原因。

**交给 AI Agent。** 让 Agent 读取 [`skills/folith-cli/SKILL.md`](skills/folith-cli/SKILL.md)，然后用一句话交代任务，例如「用 Folith 把 book.epub 翻译成简体中文，跑完告诉我进度和用量」。Agent 会先预演检查，再启动任务、汇报进度与用量，并把需要你处理的事项交回给你。

**常用命令**（完整列表见 `folith --help` 或 `folith schema --json`）：

```sh
folith connections --json                       # saved connections (no keys printed)
folith run book.epub --target 简体中文 --connection "<name>" --dry-run --json
folith run book.epub --target 简体中文 --connection "<name>" --json
folith status <job_id> --json                   # progress, blockers, delivery pre-check
folith wait <job_id> --timeout 600 --json       # wait for a task running elsewhere
folith usage <job_id> --json                    # provider-reported usage vs. estimate
folith export <job_id> --working --output ./draft
folith doctor --json                            # data folder, connections, privacy, OCR
```

其他常用能力：`init`（初始化数据目录）、`run --detach` 后台运行与 `pause` / `cancel` / `retry` / `watch` / `logs`、PDF 页码范围 `run --pages`、`export --format` 与 `snapshots`、`jobs` 搜索与 `projects`，只读的 `segments` / `findings` / `names` / `validate` / `glossary` / `tm` / `style`，以及用 `propose` / `candidates` 把修改提交为候选、交给人在桌面端采纳。

0.9.0 新增：`consistency` 生成全书一致性报告，`bible preview` 预览修改译名会影响哪些段落，`approval` 提交、批准或拒绝全书设定集工单。`bible apply`、`approval approve` 和 `approval reject` 必须由人加 `--confirm` 才会执行。

0.9.1 新增：`batch plan` / `run` / `resume` 把一个文件夹里的书逐本翻译；`--max-calls`、`--max-tokens` 给任务设用量上限（桌面端也可设置），到上限停下，已译内容保留。

0.9.3 新增：`folith run --ocr-mode auto|force|off --ocr-engine auto|tesseract|paddle|online` 可指定扫描件 OCR 模式与引擎（写入任务配置和预演计划）；`--source` 指定原文语言时 OCR 语言默认跟随该语言。

**AI Agent 通过 MCP 接入（0.9.1 新增）。** `folith mcp serve` 让本机的 MCP 客户端读取你授权的项目、提交待你处理的修改建议、导出审阅稿。**默认关闭**，需在「设置 › CLI与MCP」里**按项目开启**。Agent 读到的内容可能被它发到自己的服务器。见[接入说明](docs/agent-access.md)；目前只用本机脚本验证过，尚未在 Claude Desktop、Cursor、Cherry Studio 里验收。

- 退出码：`0` 完成 · `3` 需要人工决定，或被隐私模式拦截 · `4` 被中断或等待超时（任务保留，可用 `folith resume` 继续）· `5` 尚不能导出。
- 采纳译文、接受风险、生成交付仍在桌面端完成；命令行只给出要打开的 `gui:` 链接。
- 0.9.1 起安装包自带命令行：Windows 安装版会把 `folith` 加进终端，macOS 在「设置 › CLI与MCP」里安装终端命令（更早版本需[从源码安装](#从源码运行开发者)）。会把请求转发到云端模型的本机网关（例如 `127.0.0.1` 上的中转）不算“不联网”，请在连接设置中标记为“转发到云端”。

---

## 📸 界面预览

### 任务库
任务以封面展示，下面是当前状态和段数。左侧按运行中、待交付、已交付、有错误筛选；也可以按项目筛选、搜索，或切换成列表。中断的任务打开后可以继续。

<p align="center">
  <img src="docs/assets/qt-01-tasks.png" alt="Folith 任务库" width="1000">
</p>

### 项目：术语库与翻译记忆
术语库和翻译记忆按项目保存。确认的术语在新任务中自动使用；通过审校的句对进入本项目的翻译记忆，不会混进无关项目。每个项目还可以有自己的风格指南。「翻译判断」保存你确认过的概念译法和理由，同一项目的下一本书可以沿用。支持 XLSX / TBX / TMX 导入导出。

<p align="center">
  <img src="docs/assets/qt-02-projects.png" alt="Folith 项目术语库" width="1000">
</p>

### 设置：模型连接
在「设置 → 模型」里添加连接，并为翻译、审校、视觉分别选择用哪一条。

<p align="center">
  <img src="docs/assets/qt-07-settings.png" alt="Folith 设置：模型连接" width="800">
</p>

### 译前准备
导入后先到准备页：选原文 / 目标语言和翻译模式，三张模式卡上写着预计的调用次数和耗时；翻译哪些章节、归入哪个项目、用什么翻译风格和术语库、交付哪些文件，也在这一页决定。不常改的选项在「高级设置」里：翻译流程、切分方式、批次大小（每批 1,200–8,000 字符）、并发数、用量上限和扫描页的识别方式。

<p align="center">
  <img src="docs/assets/qt-06-prepare.png" alt="Folith 译前准备" width="1000">
</p>

### 翻译工作台
原文与译文逐段对照，原文可以直接选中复制。顶部步骤条显示「准备 → 翻译 → 审校 → 交付」进度。右侧是当前段落的操作：审校、点评、重译、按要求重译、提问、加入术语库、批注。PDF 任务可以展开原页，选中一段就在原页上定位并高亮。DOCX、EPUB、TXT、Markdown 源文件用同一入口查看原文上下文（标题路径、章节或行号，加相邻段落），并高亮匹配块。

<p align="center">
  <img src="docs/assets/qt-03-workbench.png" alt="Folith 翻译工作台" width="1000">
</p>

### 译页翻译社（可选视图）
按角色看一本书的进展：建档、术语、译员、审校、交付各有自己的位置，进度到哪、卡在哪一眼可见；点开某个角色，右侧给出它的当前内容和下一步。在「设置 → 通用 → 工作界面」选「译社」，下次打开任务时生效；默认仍是工作台。

<p align="center">
  <img src="docs/assets/qt-08-studio.png" alt="Folith 译页翻译社" width="1000">
</p>

### 交付门禁
还有未译、未审校的段落或必须处理的问题时，交付被拦下，页面逐项列出原因，点一下就能跳到对应位置；也可以先导出当前译文副本。

<p align="center">
  <img src="docs/assets/qt-04-delivery-gate.png" alt="Folith 交付门禁" width="1000">
</p>

### 生成交付
交付页用缩略图列出将要生成的文件，格式和内容一眼可分。审校完成后生成不可变的交付版本，带交付清单；也可以从已完成的译文补生成 PDF、EPUB、TMX、TBX、JSONL，不必重新翻译。

<p align="center">
  <img src="docs/assets/qt-05-delivery-ready.png" alt="Folith 生成交付" width="1000">
</p>

> 截图由 `scripts/qt_showcase_screenshots.py` 用合成的演示文档生成，不含真实用户文件。

---

## ✨ 核心特性

| 阶段 | 做什么 |
| :--- | :--- |
| **准备** | 提取段落，排除页眉页脚等噪声；扫描页由视觉模型阅读，本机 Tesseract 只负责给出每一行的位置；生成文档画像、术语候选，并带入项目术语与翻译记忆 |
| **翻译** | 按模式（快速 / 标准 / 精细）分批，每一批都带着前后文和锁定术语；进度随时落盘，可暂停、继续 |
| **审校** | 独立的审校模型对照原文逐段检查，能看到相邻段的译文；人工编辑、按要求重译、对某一段提问；重译与审校建议先生成候选，由你采用或丢弃；改过的段落重新审校 |
| **交付** | 门禁核验完整性与阻断问题；生成不可变版本；导出译文、双语、术语、记忆与交付清单 |


<p align="center">
  <img src="docs/assets/folith-workflow-zh.svg" alt="Folith 工作流程：准备 → 翻译 → 审校 → 交付" width="1000">
</p>

- **📚 长文档导入与增量更新**：PDF / DOCX / EPUB（无 DRM）/ TXT / Markdown；大文档采用虚拟化表格浏览，源稿改动后支持增量重译，不必整篇重跑。
- **🧠 全书上下文**：翻译前先做文档画像（支持长文档自适应采样）与术语抽取；跨页的代词、缩写和术语能对上。
- **📖 全书设定集**：汇总全书的人名、地名、术语与概念，可以接受候选、修改译名；自动锁定的条目单独标示。人物关系和称呼方式会进入翻译提示。入口在工作台的「术语」面板。
- **🧭 全书一致性报告与修复**：找出同一名称或术语的多种译法，预览后由你确认再统一修改。
- **🗂️ 决策记忆**：同一概念可以按语境保留多种译法并记下理由；同一项目开始下一本书时，由你勾选要沿用哪些。反复做出的同类修改会整理成风格规则候选，确认后才加入项目。
- **💎 项目级语言资产与语料检索**：术语锁定后注入每一次请求，支持受控词形归并与输出侧硬拦截；翻译记忆与双语语料检索按项目隔离复用；项目风格指南进入翻译与审校提示并参与检查；支持相同原文预览后一键传播。
- **🔍 独立审校、AI 解读与跨段检查**：审校由单独的模型完成，不是翻译模型给自己打分；按句分组成批，同一句不会被拆开。译文表格直接显示行级 QA 告警标记，审校面板提供按需只读「AI 解读」（结合关联实体与历史决策说明问题，不改译文）。问题按类别和严重程度分级，只有阻断性问题会拦住交付。
- **🛡️ 译文受保护**：重译和审校建议先作为候选显示，对比当前译文与差异，明确采用才替换；批量替换默认跳过人工编辑或人工确认过的译文；锁定段保持只读，可按需显式解锁。审校决定（确认问题、确认已解决、保留当前译文）与改写译文分开记录。
- **🧾 可审计、可恢复**：人工修改如实记录，改过的段落在采信前重新审校；审校决定保存成功后才进入项目翻译记忆；任务状态随时落盘，中断后从最后完成的批次继续。
- **📍 原位置定位**：PDF 任务可在工作台左侧打开原页，选中一段即在原页定位并高亮，扫描件也能逐句核对；DOCX、EPUB、TXT、Markdown 在原文上下文里高亮（不还原原版式）。
- **📦 可追溯的交付**：纯译文 DOCX、双语对照 DOCX、EPUB（以及默认关闭的双语 EPUB）、PDF、术语表、TMX、TBX、JSONL，以及 `delivery_manifest.json` 交付清单；生成后的版本不可修改。
- **🔐 零出境隐私模式**：可开启仅放行本机回环端点（`127.0.0.1` / `::1` / `localhost`）的隐私模式，拒绝全部远程模型调用与联网更新检查。
- **🎓 学术模式**（默认关闭）：把翻译过程、案例对比与反思导出为实践报告，适合翻译硕士（MTI）等评估场景。

「智能体」在这里的具体含义是：独立的审校角色、按你的指示重译某一段、就某一段向模型提问。它不会自作主张地改你的文档，所有改动都由你确认并留有记录。

---

## 🌍 语言、格式与规模

| | 支持 |
| :--- | :--- |
| **导入** | PDF（含扫描件）/ DOCX / EPUB（无 DRM）/ TXT / Markdown；单个文件上限 512 MB，超过请拆分后再导入 |
| **交付文件** | 纯译文 DOCX、双语对照 DOCX、流式译文 EPUB（以及默认关闭的双语 EPUB `bilingual.epub`）、PDF（保留原版式的 PDF 只适用于 PDF 来源）、原格式译文 DOCX（只适用于 DOCX 来源，默认关闭）、术语表、TMX、TBX、JSONL、`delivery_manifest.json` 交付清单 |
| **语言资产** | 术语表与翻译记忆：XLSX、CSV、TBX（V2）、TMX（1.4）导入导出；JSONL（不读写 `.ttb` / `.sdltb`） |
| **原文语言** | 自动识别，或手动选择 21 种之一：English、简体中文、繁体中文、日本語、한국어、Deutsch、Français、Español、Italiano、Português、Русский、Nederlands、Polski、Українська、Tiếng Việt、Türkçe、العربية、فارسی、עברית、اردو、ئۇيغۇرچە |
| **目标语言** | 21 种：简体中文、繁体中文、English、日本語、한국어、Deutsch、Français、Español、Русский、Português、Italiano、Nederlands、Polski、Українська、Tiếng Việt、Türkçe、العربية、فارسی、עברית、اردو、ئۇيغۇرچە |

源语言也用于扫描页的版面定位（随包的 Tesseract 只含英文、简体中文、阿拉伯文语言包，其余语言包缺失时显式报错拦截，不隐蔽降级为英文）。支持详情与验收边界见 [翻译语言支持与验收规范](docs/translation-languages.md)。没有公布速度或规模基准，不承诺某个页数下的耗时或费用：翻译质量与耗时取决于文档和你选的模型。准备页会按三种模式给出调用次数、输入 token 与耗时的估算，以此为准；语言对之间的质量差异请先用一小段样章自行验证。

> **语言验收范围：**上述为可选语言目录。新增语言对尚未完成真实模型的翻译、独立审校和阅读器质量验收；#10 保持打开，组件测试不代表质量签核。

---

## ⚙️ 模型与服务商

- **内置预设**：OpenAI、Gemini、DeepSeek、OpenRouter、SiliconFlow（硅基流动）、Moonshot / Kimi、Zhipu / GLM、Qwen / DashScope、OpenCode Go。
- **本机模型与自定义网关**：支持一键直连本机 **Ollama** / **LM Studio**（无需手填 Base URL），也支持 vLLM 或任何兼容 OpenAI API 的自定义网关。
- **多条连接与按用途思考强度**：翻译、审校、视觉可以各用一条已保存的连接，并按用途分别选择推理模型（如 DeepSeek-R1、OpenAI o 系列）的思考强度或关闭思考；视觉连接只在任务含扫描页时才校验。
- **模型目录**：OpenAI 兼容服务商与 Gemini 可以自动获取可用模型；实际能否调用以「测试并保存」为准。

---

## 🔒 隐私与数据

- **零出境隐私模式**：在「设置」中开启后，Folith 仅放行本机回环端点（`127.0.0.1` / `::1` / `localhost`），拒绝全部远程模型调用与在线更新检查；「完全本地」标记依据真实调用计数判定，中途关闭即取消。本机网关如果会把请求转发到云端，必须在连接里标记为「本机网关 · 转发到云端」，否则隐私模式不会拦截它。
- **发给谁**：常规模式下，文档文本、扫描页图片会发送给**你自己配置的**模型服务商，由对方处理，适用对方的隐私条款；审校面板的只读「AI 解读」只发送白名单字段（原文、译文、问题类型与证据摘要），结果不写入交付物。请先确认文档允许这样处理。
- **不上传其他内容**：应用本身没有遥测、统计或账号系统。除模型服务商外，唯一的外部网络请求是读取 GitHub Releases 上的最新版本信息（支持启动后台检查，可在「设置」中关闭，隐私模式下自动跳过，也可手动点「检查更新」）；只有你点了更新，或在 Windows 上打开「自动下载更新」，才会从 GitHub 下载更新包；请求不附带任何文档数据。
- **数据在本机**：任务、术语、翻译记忆和设置保存在本机数据目录——macOS：`~/Library/Application Support/Folith/data`；Windows：`%LOCALAPPDATA%\Folith\data`。
- **API Key 怎么存**：保存在数据目录里的本地 JSON 配置文件中（权限 0600，仅当前用户可读），**不在系统钥匙串里**，也没有额外加密。全量数据备份默认排除连接凭据文件；请不要把数据目录同步到公共位置或分享给他人。详见官网[隐私说明](https://folith.de/zh/privacy/)。

---

## 💰 费用

Folith 本身免费开源。翻译产生的模型调用费用由你和模型服务商结算，使用的是你自己的 API Key。准备页会按「快速 / 标准 / 精细」三种模式分别估算这份文档大约需要的调用次数、输入 token 与耗时，开始前可以对比；估算只是参考，实际用量取决于文档和所选模型。全书设定集会让提示词变长，输入 token 可能比 0.8.9 多。

---

## ⚠️ 已知限制

- 智能 QA 分诊为实验功能，默认关闭。
- 双语文件互操作（XLIFF 1.2 安全往返，以及在合成夹具 / 公开厂商样本上的受限 XLIFF 2.0、SDLXLIFF、MQXLIFF 读写）尚未经 Trados Studio / memoQ 桌面客户端实机回读，也未完成真人译员试用（移至 1.0 前）；不读写 `.ttb` / `.sdltb`。逐格式支持边界见[支持边界声明](docs/v0.9.0-acceptance/support-boundary.md)。
- macOS 安装包仅支持 Apple 芯片和 macOS 15.8.2 或更高；未签名、未公证。
- Windows 安装包未签名；Windows 10 x64、ARM64 Windows 和干净虚拟机上的兼容性尚未验证。
- 最终安装包的部分人工验收项（系统文件面板、中文输入法、睡眠 / 唤醒、首次放行、真实模型服务等）可能在发布后才完成，每个版本已验证和待验证的范围以对应的[发布说明](docs/release-notes-0.9.2.1.md)为准。
- 不支持有 DRM 的 EPUB；双语对照 EPUB（`bilingual.epub`）默认关闭，需要时在准备页勾选。
- 表格和文本框里的图片不会保留到译文 DOCX；双语对照 DOCX 不含图片。
- 默认导出的是新生成的文件，不会写回原 DOCX 的版式；DOCX 来源可在交付选项中另开「原格式译文」（`original_format.docx`），在原文件上写回译文并保留样式、表格、脚注与页眉页脚，默认关闭，尚未做原生 macOS / Windows 人工验收。
- 简体中文以外的界面语言属于实验功能；译社和全书设定集里有个别状态文字仍显示中文。
- 大任务（约一万段）保存后仍有停顿：Windows 源码运行实测中位约 1.9 秒，从任务库打开约需 3.5 秒。
- 全书设定集不保证译名更统一：小样本对比没有看到稳定差异。
- 译完后修改一条译名，原文命中该词条的段落都会列为「必须处理」并挡住交付，需要在审校页逐段确认。
- 译社右侧栏可能显示本机完整路径，其中含电脑账户名，分享截图前请留意。
- 扫描页由视觉模型识别，可能出错，请对照原页检查。
- 自动审校不能替代人工校对，个别误读可能不会被发现；正式出版前请通读全文。
- 术语步骤没有收录的人名，前后译法不同时不会提醒；重要人名请在开始翻译前加入术语表。
- 导出的 EPUB 可能丢失正文与注释之间的跳转链接，以及斜体、粗体；计划在 0.9.3 改进。

---

## 🌐 界面语言

界面默认简体中文。English、Español、Русский、العربية、Français、Deutsch 为实验功能，界面文案已齐全，阿拉伯语已完成全界面镜像与 RTL 导出验收（详见 [阿拉伯语验收文档](docs/arabic-acceptance-2026-10-26.md)）；除中文外的母语独立审阅仍在推进中。详见 [外观与多语言边界](docs/i18n/README.md)。

---

## ❓ 常见问题

**第一次打开被系统拦住？** 应用未签名、未公证。先打开一次并关掉提示，再到「系统设置 → 隐私与安全性 → 安全性」点「仍要打开」（部分版本要先点「打开」），输入登录密码。该按钮约保留一小时。不要全局关闭 Gatekeeper。

**「测试并保存」失败？** 检查 API Key、模型名和接口地址是否正确。如果你开着系统代理或 VPN，代理可能返回 502 之类的错误，可以先关闭代理再试，或把服务商域名加入直连。自定义网关请确认兼容 OpenAI API。

**扫描页识别错了？** 识别由视觉模型完成，可能出错。先在工作台用原页对照核对；可以换一个更强的视觉模型，在「设置」里单独配置视觉连接后重新扫描。

**任务中断了怎么办？** 进度会随时落盘。在任务库里打开该任务，点「继续翻译」，会从最后完成的批次接着做，成功的批次不会重跑。

**怎么更新、卸载、清除数据？** 应用支持启动时在后台检查新版本并在侧栏提示（可在「设置」中关闭，隐私模式下静默跳过），也可以随时手动点「检查更新」。从 0.9.0.1 起，macOS 版和 Windows 安装版点一次就会自己下载、校验、安装并重新打开。0.9.0 及更早版本，以及 Windows 便携版，需要到 [官网（folith.de）](https://folith.de/zh/) 或 [GitHub Release 页](https://github.com/xueyang-dev/Folith/releases/latest)下载新安装包，macOS 拖进「应用程序」替换旧版，Windows 直接运行新安装程序。任务和设置会保留。

升级前先退出 Folith，备份整个数据文件夹（位置见「隐私与数据」）。0.8.9 及更早版本在保存时可能覆盖暂时读不出来的翻译记忆，建议升级到最新版；升级后不建议再换回旧版。卸载或删除前，请先导出需要保留的译文与 TMX / TBX。

- macOS：把 `Folith.app` 拖进废纸篓只卸载应用，任务和设置保留。要完全清除，退出应用后删除 `~/Library/Application Support/Folith`、`~/Library/Logs/Folith` 和 `~/Library/Preferences/com.folith.QtDesktop.plist`。
- Windows：在「设置 → 应用」里卸载安装版，或直接删除便携版文件夹，都只移除应用。要完全清除，退出应用后删除 `%LOCALAPPDATA%\Folith`。

### 反馈

- 官方网站：[folith.de](https://folith.de/zh/)
- 问题与建议：[GitHub Issues](https://github.com/xueyang-dev/Folith/issues)
- 邮件：xydev@outlook.sa（也可以在应用「设置」里找到入口）

---

## 🗺️ 路线图

**已经具备**：Qt 原生桌面客户端（Windows x64 安装版 / 便携版、macOS Apple 芯片）；PDF（含扫描件）/ DOCX / EPUB / TXT / Markdown 导入与源稿更新增量重译；大文档虚拟化表格；扫描页以视觉模型为主；项目内的术语、翻译记忆与双语语料检索；零出境隐私模式与 Ollama / LM Studio 本机模型直连；多条模型连接与按用途思考强度；跨段审校、行级 QA 告警与只读 AI 解读；相同原文传播；候选采用与人工译文保护；原位置定位；交付门禁与不可变交付版本；译页翻译社；全书设定集、一致性报告与项目风格指南；决策记忆与风格规则提炼；命令行与 MCP 接入；应用内更新。每个版本的具体变化见[变更日志](CHANGELOG.md)。

**下一步**：

- [x] 安装包自带命令行，并支持通过 MCP 让 AI Agent 接入（0.9.1）
- [x] 决策记忆：按语境保留的译法和风格规则，可在同一项目的下一本书沿用（0.9.2）
- [ ] 从译者以前的译文学习文风，用于新书（计划 0.9.3）
- [ ] EPUB 保留注释跳转、斜体和粗体，并支持导入更多电子书格式（计划 0.9.3）
- [ ] 代码签名与公证
- [ ] 在更多 Windows 版本和干净虚拟机上验收
- [ ] 双语 CAT 文件在 Trados Studio / memoQ 桌面端的实机回读与真人译员试用（1.0 前）
- [ ] DOCX 原格式写回的原生 macOS / Windows 人工验收（功能已内置，默认关闭）
- [ ] 翻译记忆模糊匹配接入翻译与质量验收
- [x] 文档源稿更新与增量重译

---

## 📖 文档

- [官方网站（folith.de）](https://folith.de/zh/) · [在线快速上手](https://folith.de/zh/guide/) · [隐私说明](https://folith.de/zh/privacy/)
- [最新发布说明（v0.9.2.1）](docs/release-notes-0.9.2.1.md)
- [双语文件支持边界声明](docs/v0.9.0-acceptance/support-boundary.md)
- [发布计划](docs/release-plan.md)
- [项目与长期记忆](docs/project-memory.md)
- [TBX 与 Trados Studio 2026 `.ttb` 兼容说明](docs/tbx-trados-ttb-compatibility.md)
- [译文 EPUB / DOCX 导出](docs/epub-export.md)
- [OCR 与视觉阅读](docs/ocr-subsystem.md)
- [架构与能力边界](docs/architecture-boundaries.md)
- [智能 QA 分诊设计（v0.8.1 规划，英文）](docs/qa-triage-v0.8.1.md)
- [变更日志](CHANGELOG.md)
- [参与贡献](CONTRIBUTING.md)

---

## 📄 许可证

本项目基于 [MIT License](LICENSE) 开源。

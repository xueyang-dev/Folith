## 中文

# Folith 0.9.0

本版主题是「译页翻译社」和「全书设定集」：让你看得到一本书的翻译团队在做什么，并把人名、称谓和术语当作全书资产来管理。

### 数据安全修复
**建议所有用户升级。**

- 修复：保存时如果翻译记忆文件暂时读不出来（例如被其他程序占用），原有翻译记忆可能被整个覆盖（0.8.9 及更早版本存在）。现在读取失败时中止保存，原文件不动；文件损坏时先留底。
- 同类问题一并修复：系统项目数据、段落批注、未提交的草稿、连接配置。
- 任务状态文件损坏时，任务不再启动，原文件保留，不调用模型。

### 新功能
- **译页翻译社**：新视图，按角色展示任务进展。在「设置 › 通用 › 工作界面」中选择「译社」，下次打开任务时生效。
- **全书设定集**：汇总全书的人名、地名、术语与概念，可接受候选。自动锁定的条目单独标示；「已确认」包括你确认的条目，也包括模型审校通过的条目。
- **称谓与身份规则**：人物关系和称呼方式会进入翻译提示。
- **修改设定先预览**：应用前列出受影响的段落，确认后才改（命令行）。
- **全书一致性报告与修复**：检查同一名称或术语的多种译法，预览后由你确认再修改。
- **项目风格指南**：支持检查项，并可随项目迁移。
- **界面改版**：任务库、准备页、工作台、审校页、交付页和设置窗口换成统一的新版面。
- **交付页**按文件缩略图显示格式和内容，双语、译文、术语表一眼可分；「冻结交付」改称「生成交付」，行为不变，生成后仍不可修改。
- **批次大小可自定义**：准备页的高级设置里，除三个预设外，可以用滑块选每批 1,200–8,000 字符，并提示适合多大上下文的模型（估算）。批次大，请求更少，但更容易漏段或超时。

### 改进与修复
- 保存译文后的界面停顿缩短，大任务首次打开审校页明显变快。
- 修复：Windows 上源文件正被其他程序读取时，点「开始」会提示保存失败、任务不启动。
- 窗口缩窄时，主按钮和多处说明文字能完整显示。
- 大纲对已排除章节的标注更正。
- 深浅色切换、界面动画、导出进度提示等修复。

### 升级须知
升级前请先退出 Folith，备份整个数据文件夹。不建议升级后再换回旧版：0.8.9 能打开 0.9.0 的任务，也能编辑和导出，但用不上全书设定集；如果在 0.8.9 里继续翻译，任务的部分设置会被改成旧版的，包括在线文字识别设置。

数据文件夹位置：
- macOS：`~/Library/Application Support/Folith/data`
- Windows：`%LOCALAPPDATA%\Folith\data`

### 已知限制
- 大任务（约一万段）保存仍有停顿：Windows 源码运行实测 20 次，保存到可继续操作中位约 1.9 秒，其中 3 次界面卡住 1–1.5 秒。从任务库打开万段任务约需 3.5 秒。
- 全书设定集不保证译名更统一：小样本对比没有看到稳定差异。提示词更长：同一样本单次实跑，输入 token 约 7.0 万，0.8.9 两次为 5.4 万和 6.4 万；总 token 约 10.9 万对 9.4 万和 10.4 万（单次小样本，仅供参考）。
- 译完后修改一条译名，原文命中该词条的段落都会列为「必须处理」并挡住交付，同姓的其他人物也可能被连带（例如改 Miss Bennet 会带上 Mr. Bennet 的段落）。重新审校不会解除，需要在审校页逐段点「确认已解决」或「保留当前译文」。0.8.9 也是如此。如果这些段落同时变回「尚未审校」，还要再审校一次才能交付。
- 译社右侧栏可能显示本机完整路径，其中含电脑账户名，分享截图前请留意。
- 0.9.0 之前排除过段落的旧任务，大纲里可能显示「未能定位」。
- 本机网关如果实际转发到云端，需在连接里勾选「本机网关 · 转发到云端」，否则隐私模式不会阻断。

## English

# Folith 0.9.0

This release adds the Folio Editorial Studio and the Book Bible: see what the translation team is doing on a book, and manage names, forms of address and terms as book-wide assets.

### Data safety
**We recommend that everyone upgrade.**

- Fixed: if the translation memory file was temporarily unreadable during a save (for example, held by another program), the existing memory could be overwritten (present in 0.8.9 and earlier). The save now stops and leaves the file alone; a corrupt file is backed up first.
- The same class of problem is fixed for system project data, segment notes, unsubmitted drafts and connection settings.
- A damaged task state file now stops the task, keeps the file, and makes no model call.

### New
- **Folio Editorial Studio**: a view of task progress by role. Choose “Editorial Studio” under Settings › General › Workspace; it applies the next time you open a task.
- **Book Bible**: people, places, terms and concepts across the whole book, with candidate acceptance. Auto-locked entries are labelled separately; “confirmed” covers entries you confirmed and entries that passed the model review.
- **Address and identity rules**: relationships and forms of address are passed to the translation prompt.
- **Preview before changing the bible**: see the affected segments and confirm before anything changes (command line).
- **Book-wide consistency report and repair**: finds different renderings of the same name or term; you preview and confirm before anything changes.
- **Project style guide**: with checks, and it travels with the project.
- **Redesigned interface**: the task library, setup, workbench, review, delivery and settings share one new layout.
- The **delivery page** shows file thumbnails with format and content, so bilingual, translation-only and glossary files are easy to tell apart. “Freeze delivery” is renamed “Generate delivery”; it behaves the same and the result still cannot be changed.
- **Custom batch size**: in the advanced settings of the setup page, besides the three presets, a slider sets each batch from 1,200 to 8,000 characters and shows which model context size it suits (an estimate). Larger batches mean fewer requests, but skipped segments and timeouts are more likely.

### Improvements and fixes
- Shorter pauses after saving a translation, and a much faster first opening of the review page on large tasks.
- Fixed: on Windows, starting a task could fail with a save error while another program was reading the source file.
- In narrow windows, the main button and many descriptions now show in full.
- Corrected outline labels for excluded sections.
- Fixes to light/dark switching, animations and export progress.

### Upgrading
Before upgrading, quit Folith and back up the whole data folder. Going back to an older version afterwards is not recommended: 0.8.9 can open, edit and export 0.9.0 tasks, but it cannot use the Book Bible; if you continue translating in 0.8.9, some task settings are replaced with the old version's, including the online text recognition settings.

Data folder:
- macOS: `~/Library/Application Support/Folith/data`
- Windows: `%LOCALAPPDATA%\Folith\data`

### Known limitations
- Saving still pauses on very large tasks (about 10,000 segments): in 20 saves on Windows, run from source, the median was about 1.9 s until you can continue, and 3 of them froze the window for 1–1.5 s. Opening such a task from the task library takes about 3.5 s.
- The Book Bible does not guarantee more consistent names: small comparisons showed no stable difference. Prompts are longer: in one run on the same sample, about 70k input tokens against 54k and 64k in two 0.8.9 runs, and about 109k total tokens against 94k and 104k (a single small sample).
- After you change a translation in a finished task, every segment whose source matches that entry is listed as must-fix and blocks delivery, possibly including other people with the same surname (changing Miss Bennet also flags Mr. Bennet segments). Reviewing again does not clear them: confirm or keep each segment on the review page. 0.8.9 behaves the same way. If those segments also go back to “not reviewed”, review them once more before delivery.
- The side panel of the Editorial Studio can show full local paths, which include your computer account name. Check screenshots before sharing them.
- Older tasks with excluded segments may show "not located" in the outline.
- A local gateway that actually forwards to the cloud must be marked "Local gateway · forwards to cloud", or privacy mode will not block it.

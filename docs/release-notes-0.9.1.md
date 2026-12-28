## 中文

# Folith 0.9.1

本版主题是「让 AI Agent 和终端用上 Folith」：安装包自带命令行，本机的 AI Agent 可以在你授权的范围内读取项目，多本书可以排队翻译，任务可以设用量上限。

### 新功能
- **AI Agent 访问（MCP）**：Claude Desktop、Cursor、Cherry Studio 等客户端可以读取你授权的项目和任务、查术语与翻译记忆，并按你的设置提交待处理的修改建议、导出审阅稿。**默认关闭**，在「设置 › AI Agent 访问」里按项目开启。Agent 不能直接改定稿、接受风险或生成交付；每次访问都有记录。读到的内容可能被 Agent 发到它自己的服务器。见[接入说明](https://github.com/xueyang-dev/Folith/blob/v0.9.1/docs/agent-access.md)。
- **安装包自带命令行**：Windows 安装版把 `folith` 加进当前用户的终端；macOS 在设置里安装或移除终端命令。安装 Python 不再是前提。
- **批量翻译**：`folith batch plan` / `run` / `resume` 按文件夹或清单逐本处理，单本失败不影响其他，可只重试失败项。
- **用量上限**：按调用次数和 token 给任务设上限（准备页或命令行），到 80% 提醒，到 100% 暂停，已译内容保留，提高上限后继续。只算用量，不显示金额。
- **项目资产的命令行导入导出**：建项目，导入和导出术语表、翻译记忆、风格指南。
- 准备页可以为单个任务打开「开工前先审批全书设定集」，默认关闭。

### 改进与修复
- 在大任务里改一条译名后保存明显变快（本机测试，1000 段约 14 秒降到 1 秒内）。
- 用量估算按实际调用记录重新校准。
- 导入中断不再留下永远无法启动的任务，用原文件重新运行即可恢复。
- 敲错命令时显示用法并退出，不再打开应用。
- 界面文字截断、换行和事件里显示本机路径的问题修复。
- 窄窗口里点开「用量上限」会滚到能看见的位置；「开工前确认译法」冲突很多时，按钮不再被挤出屏幕；AI Agent 的最近访问记录能看全。
- 项目术语（手动添加、导入、从任务提升）以前没有进入翻译提示词和事后检查，现在会。用旧版本翻译的书可能没有用到这些术语。
- 选「保留变体」后，交付检查会立即按新决定更新；撤销决定也一样。
- 审校资料很长时不再丢掉目标语言和风格要求；此前整批审校失败的段落可以重试。
- 目标是英文等非中文语言时，自动术语不再被译成中文并锁定；已经锁定的术语不会自动改动，请在术语表里检查。
- 非中文目标的交付文件，标题、图例、目录等固定文字改用目标语言；英文等界面补译了残留的中文。
- 导入 Markdown 时，中文脚注、只有一个词或一个网址的脚注不再丢失。此前这些脚注整条不进入翻译，也没有提示。
- 按原格式导出 Word 时保留超链接和脚注；译文里对不上位置的链接放在段末并标「↗」，请核对。
- 按原格式导出 Word 时，不再丢掉与文字同段的图片、公式、尾注、批注标记和分页符；目录、页码、交叉引用仍可在 Word 里更新，页眉、页脚和表格保持原样。用旧版本导出过这类文件的，建议重新导出并核对。
- 导入 Word 时，内容控件里没有进入翻译的文字现在会在导入范围里说明。
- Windows：保存任务的瞬间程序被强行结束，任务不再丢失。
- 任务库重新显示原书封面：EPUB 用书里的封面，PDF 用第一页。
- 下拉列表按最长的一项显示，选项文字不再被切掉。
- 命令行换用另一个已保存的连接时，使用该连接自己的模型；此前沿用默认连接的模型名，请求会被服务商拒绝。

### 升级须知
- 从 0.9.0.1 起可在应用内一键更新（Windows 便携版需手动下载）。升级前请退出 Folith 并备份整个数据文件夹。
- 加入命令行后，Windows 安装包约大 27 MB。
- 没交付的旧任务，译文里残留项目术语原文或丢了型号时会被拦下，改掉提示里指出的那一段即可，不用重译。
- 旧的 Markdown 任务保持原样，不会自动补上漏掉的脚注。需要的话，打开已译完的任务，在「任务」菜单选「更新源文件…」，再选一次原文件：漏掉的脚注会作为新段加入，等待翻译；带脚注标记的段落需要确认或重译，其余译文不变。重新导入同一个文件只会回到旧任务，补不上脚注。
- 已交付的版本和文件不变；要给它补生成其他格式，得先改好被指出的段落。

### 已知限制
- **人名、术语很多的长书，改一段后台要存约 35 秒**（在一本约 2,500 段的书上测得）；短的任务不受影响。下一版 0.9.2 会修复。
- **按原格式导出 Word**：译文段落沿用原来的段落样式，但直接加在文字上的字体、字号和颜色不会带过来；夹在句子中间的图片、公式和内容控件会移到段末；表格、脚注、页眉页脚和内容控件里的文字仍不翻译。
- **真实客户端未验收**：MCP 只用本机脚本验证过，尚未在 Claude Desktop、Cursor、Cherry Studio 里实测。
- **Windows 黑窗闪现没法确认**：自动检查无法判断客户端启动 `folith` 时屏幕上是否闪过控制台窗口。
- **用量估算只在英译中任务上核对过**，其他语言方向可能偏差较大。
- `folith resume <任务ID>` 无法恢复导入到一半的任务（没有原文件），需用原文件重新 `folith run`。
- 原生窗口与屏幕阅读器（VoiceOver 等）未做专门验收。
- [0.9.0 发布说明](https://github.com/xueyang-dev/Folith/blob/v0.9.1/docs/release-notes-0.9.0.md)列出的已知限制仍然适用。

## English

# Folith 0.9.1

This release lets AI agents and terminals use Folith: the installers ship a command line, a local AI agent can read the projects you authorise, several books can be queued, and a task can have a usage cap.

### New
- **AI agent access (MCP)**: clients such as Claude Desktop, Cursor and Cherry Studio can read the projects and tasks you authorise, look up terms and translation memory and, if you allow it, submit suggestions for you to decide on and export a review copy. **Off by default**; turn it on per project in Settings › AI Agent access. An agent cannot change final translations, accept risks or generate a delivery, and every access is logged. What it reads may be sent to the agent's own servers. See the [setup guide](https://github.com/xueyang-dev/Folith/blob/v0.9.1/docs/agent-access.md) (in Chinese).
- **Command line in the installers**: the Windows installer adds `folith` to your user terminal; on macOS you install or remove the terminal command in Settings. Python is no longer required.
- **Batch translation**: `folith batch plan` / `run` / `resume` work through a folder or a list one book at a time; one failure does not stop the others, and you can retry only the failed ones.
- **Usage caps**: cap a task by calls and tokens (on the setup page or the command line). You are warned at 80%, the task pauses at 100%, translated work is kept and you can raise the cap and continue. No money amounts are shown.
- **Project assets from the command line**: create projects and import or export glossaries, translation memory and style guides.
- The setup page can turn on "approve the Book Bible before starting" for one task. Off by default.

### Improved and fixed
- Saving after changing one name in a large task is much faster (local test, 1,000 segments: about 14 s to under 1 s).
- The usage estimate was refitted to recorded model calls.
- An interrupted import no longer leaves a task that can never start; run the original file again.
- A mistyped command prints usage and exits instead of opening the app.
- Fixes for truncated or wrapping interface text and local paths shown in event text.
- In small windows, opening the usage cap scrolls it into view; a long list of conflicts no longer pushes the approval buttons off the screen; recent AI agent activity is no longer cut off.
- Project glossary terms (added, imported or promoted from a task) were not used in translation prompts or checks before; they are now. Books translated with earlier versions may not have used them.
- Choosing to keep variants now updates the delivery check at once, and so does withdrawing that choice.
- Large review requests no longer lose the target language and style rules; segments that failed review this way can be retried.
- For English and other non-Chinese targets, automatic terms are no longer translated into Chinese and locked. Terms already locked are not changed; check your glossary.
- For non-Chinese targets, the fixed text in delivered files (headings, legends, contents and the like) is now in the target language; leftover Chinese in the English and other interfaces has been translated.
- Importing Markdown no longer loses footnotes without spaces: Chinese notes and notes that are a single word or a URL. They used to be left out of the translation without any notice.
- Exporting Word in its original format keeps hyperlinks and footnotes; a link that cannot be placed in the translation goes to the end of the paragraph, marked "↗", for you to check.
- Exporting Word in its original format no longer drops pictures, formulas, endnotes, comment marks and page breaks that share a paragraph with text. Tables of contents, page numbers and cross-references can still be updated in Word, and headers, footers and tables stay as they were. If you exported such files with an earlier version, export them again and check them.
- When importing Word, text inside content controls that is not translated is now listed in the import scope.
- Windows: force-quitting the app at the moment a task is saved no longer loses the task.
- The task library shows real book covers again: the EPUB's own cover, or the first page of a PDF.
- Drop-down lists are as wide as their longest option, so the text is no longer cut off.
- When the command line uses another saved connection, it uses that connection's own model. Before, it kept the default connection's model name and the provider rejected the request.

### Upgrading
- From 0.9.0.1 the app can update itself in one click (the Windows portable ZIP still needs a manual download). Quit Folith and back up the whole data folder first.
- With the command line included, the Windows installer is about 27 MB larger.
- Unfinished tasks may now be blocked where a project term's source text or a model number was left or lost; edit the segment named in the message. No retranslation needed.
- Existing Markdown tasks stay as they are and do not gain the missing footnotes by themselves. To add them, open the finished task, choose “Update source file…” in the Tasks menu and pick the original file again: the missing notes are added as new segments to translate, paragraphs that carry a note mark need to be confirmed or retranslated, and all other translations stay. Importing the same file again only returns to the old task and does not add the notes.
- Delivered versions and files are unchanged; to add another format to one, fix the named segment first.

### Known limitations
- **In a long book with many names and terms, saving one edited segment takes about 35 seconds in the background** (measured on a book of about 2,500 segments); short tasks are not affected. The next version, 0.9.2, fixes this.
- **Word export in the original format**: fonts, sizes and colours set directly on text (rather than through a style) are not carried over to translated paragraphs; pictures, formulas and content controls inside a sentence move to the end of the paragraph; text in tables, footnotes, headers, footers and content controls is still not translated.
- **Not yet tried with real clients**: MCP was verified with a local script only, not in Claude Desktop, Cursor or Cherry Studio.
- **Console flash on Windows not confirmed**: automated checks cannot tell whether a console window flashes when a client starts `folith`.
- **The usage estimate has only been checked on English to Chinese**; other directions may differ considerably.
- `folith resume <task id>` cannot recover a half-imported task, which has no source file; run `folith run` on the original file.
- Native windows and screen readers such as VoiceOver have not had a dedicated acceptance pass.
- The known limitations in the [0.9.0 release notes](https://github.com/xueyang-dev/Folith/blob/v0.9.1/docs/release-notes-0.9.0.md) still apply.

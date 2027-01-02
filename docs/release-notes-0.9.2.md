## 中文

# Folith 0.9.2

本版主题是「译者判断与决策记忆」：Folith 开始记住你为什么这样译——同一概念在不同语境下的译法、确认理由与重复修改形成的新风格规则，可以沉淀到项目里并在下一本书复用；同时完成了界面改版与一批来自真实长书翻译的质量和性能修复。

### 新功能
- **语境化概念决策**：同一个概念可以为不同语境保留多种译法，并记录确认理由；不再只能在「强制统一」和「完全放开」之间二选一。
- **跨任务决策记忆**：任务里确认过的概念决策和理由会沉淀到所属项目中；同一项目新建下一本书时，译前准备页会列出可沿用的历史判断，由你勾选并在点击开始翻译后才会生效，不会静默套用。
- **从人工修改提炼风格规则**：你在审校或工作台里反复做出的同类修改，会自动汇总为风格规则候选，按书逐条交由你确认后再加入项目风格规则。

### 界面与交互
- **视觉与按钮统一**：全局按钮改用纯色交互状态并统一字重、圆角与高度，统一日间与夜间模式的通知、提示、确认框、表单报错与三档外观切换胶囊；语言选择器在名称前显示浅色缩写方块。
- **译前准备页重新设计**：书的封面、翻译范围（按章节显示选中的部分）与所属项目集中在一侧，语言、翻译模式、翻译风格与术语库在另一侧，成品用文件卡片勾选，去掉了重复的说明小字；批次大小、用量上限和全书设定集审批等不常改的选项收进「高级设置」。「设置 › 任务默认值」使用同样的三张模式卡（快速 / 标准 / 精细）。
- **双语 EPUB 转为正式输出格式**：不再标注「实验」，仍默认关闭，需要时在准备页勾选。
- **审校与交付**：审校问题列表按问题类型分组并用段号与原文摘录区分条目；交付页将未译段落、待审校与交付阻断整合为可操作的检查清单，合并连续未译段并支持一键定位；译前交付选择复用文件缩略图并区分主要成品与辅助产物。
- **译社视图**：全书全局进度集中在顶部概览条，右侧工位详情仅展示当前选中成员的模型、批次、负责段落与实际状态，窄窗口保留角色简称，人工解决问题后立即刷新交付状态。
- **设置重组与错误引导**：译前连接报错可直接跳到对应连接并定位出错字段；「视觉与识别」「存储」「模型」「关于」「CLI 与 MCP」页面重排，首次配置模型时只展示单一入口，支持在「设置 › 通用」和引导中预览并切换「传统 CAT」与「译社」。

### 质量与性能修复
- **统一译名时保留复合名称**。例如，“Crown” 和 “Crown colophon” 分别登记后，即使两者出现在同一段，也可以只把“皇冠”改为“皇冠出版社”，保留“皇冠标识”。
- **长书改译保存大幅提速**：修复人名和术语很多的长书在修改一段译文后全书一致性核对过慢的问题（实测 2,538 段、1,150 个名称的书，核对耗时从约 35 秒降到约 2 秒）。
- **批次错位检测与定向恢复**：模型把批次内相邻段落译错位、合并或重复时会被自动检出，并且只重译受影响的段落，不波及正常段落。数字能由本段原文解释时（例如 `1.2 million` 译为「120万」），不再被当成错位而拦住导出。
- **审校时效、补审与回退守卫**：审校完成后不再立刻被误标为过期，全量审校模式会按每条回执精准对账并自动补齐缺失或失效段；同段存在多处语义问题时先合并为单份完整修订再送盲审，并新增跨段引文缺右引号复核与候选采用回退守卫（拦截删注号、邻段重复译文或新引入术语/数字冲突的候选）。
- **数字、词形、PDF 索引与误报修复**：
  - 译文中的中文数字、德文数字格式（如 `1.000`、`2,5`）、德文日期和常见缩写、其他语言量级词、文字负号以及句末紧贴句号前的数字（如 `1997.`）不再漏检或误报。
  - 注释里的网址带有人名或片名、引号内小写前缀词缀以及带问号书名后的原文括号注释不再触发误报。
  - `making`、`writing` 等词形变化术语恢复正常命中；PDF 多栏索引续行与重排 PDF 上标注号保留进一步完善；批量替换术语后可直接从提示条撤销。
- **切换主题或阅读字体时偶发闪退**：已修复。
- **旧任务续跑兼容**：0.9.2 之前开始的任务在继续翻译时保留原有的请求策略。

### 升级须知
- 从 0.9.0.1 起可在应用内一键更新（Windows 便携版需手动下载）。升级前请退出 Folith 并备份整个数据文件夹。
- 新版概念决策与项目先例记忆已对旧版本读写做备份保护，但仍不建议跨版本反复降级使用同一数据目录。

### 已知限制
- **自动审校不能替代人工校对**：个别词义误读可能不会被发现，正式出版前请人工通读。
- **未登记的人名不检查前后一致**：术语步骤没有收录的人名如果前后译法不同，不会收到提醒；重要人名请在开始翻译前补进术语表。
- **对话标点可能不统一**：原文用破折号引出对话时，同一本书的译文可能混用引号和破折号，偶尔缺少一侧引号。
- **EPUB 脚注跳转与局部格式**：导出 EPUB 时，正文与注释之间的跳转链接以及斜体、粗体可能丢失，计划在 0.9.3 改进。
- **审校修复拒绝后不自动二次修复**：单次修复被判定未通过或拒绝后，不会自动触发第二轮修复。
- **特定数字与重复文本边界**：德文钟点写法与跨段落重复文本暂未纳入专项检查。
- **部分原定规划项延后**：译后跨段语义回查（后文定义、回指与隐喻呼应）尚未包含在本版；真实书籍的能力评测基线尚未完成，故本版发布说明不对整书翻译质量提升幅度做量化宣称。
- [0.9.1 发布说明](https://github.com/xueyang-dev/Folith/blob/v0.9.2/docs/release-notes-0.9.1.md) 与 [0.9.0 发布说明](https://github.com/xueyang-dev/Folith/blob/v0.9.2/docs/release-notes-0.9.0.md) 中未标注已修复的已知限制仍然适用。

## English

# Folith 0.9.2

This release focuses on **Translator Judgment & Decision Memory**: Folith now remembers why a translation choice was made—context-specific term translations, rationales, and style rules distilled from repeated edits—so they carry over to later chapters and the next book in a project, alongside a broad interface rework and pipeline fixes from real long-book runs.

### New
- **Contextual concept decisions**: A concept can keep multiple translations tied to the context each belongs to, along with the reason it was chosen, rather than forcing an all-or-nothing lock.
- **Cross-task decision memory**: Confirmed concept choices and rationales are saved to the project and offered on the prepare page of the next job. Nothing is applied silently until you tick it and start the translation.
- **Style-rule candidates from human edits**: Repeated manual edits are surfaced as style-rule candidates for you to review and confirm, one book at a time.

### Interface and workflow
- **Consistent controls and themes**: Buttons now use solid interactive states with uniform weights, radii and heights; notices, confirmations, form errors, badges and the three-stop theme switcher (Auto / Light / Dark) are unified across light and dark modes, and language pickers display compact code badges.
- **Redesigned prepare page**: The book cover, translation range (with the selected chapters shown on a strip) and project sit on one side; languages, translation mode, style and termbase on the other; outputs are picked as file cards, and repeated small print is gone. Rarely changed options such as batch size, usage cap and Book Bible approval are folded into Advanced settings. Settings › Task defaults uses the same three mode cards (Fast / Standard / Thorough).
- **Bilingual EPUB is now a regular output**: It is no longer marked experimental. It stays off by default; tick it on the prepare page when you need it.
- **Review and delivery**: Review findings are grouped by issue type with segment numbers and source excerpts; the delivery page turns untranslated segments, pending reviews and delivery blockers into an actionable checklist with merged untranslated ranges and direct jump links; pre-translation delivery options reuse file thumbnails and separate primary deliverables from supporting outputs.
- **Editorial Studio view**: Book-wide progress is consolidated in the top overview bar, while the seat inspector shows only the selected member's own model, batch, assigned segments and live status; narrow windows keep compact role labels, and resolving an issue manually refreshes delivery readiness immediately.
- **Settings and setup guidance**: Connection errors on the prepare page link straight to the offending field; Vision & OCR, Storage, Model, About, and CLI & MCP pages are reorganised, with side-by-side previews to switch between Classic CAT and Editorial Studio.

### Quality and performance fixes
- **Name unification preserves registered compounds.** When *Crown* and *Crown colophon* are registered separately, you can update the translation of *Crown* without changing the colophon’s name, even in the same paragraph.
- **Much faster saving on long books with many names**: Checking book-wide consistency after editing a segment no longer re-scans every name over the whole text (measured on a 2,538-segment book with 1,150 names: ~35 s down to ~2 s).
- **Batch alignment detection and targeted recovery**: Misaligned, merged or duplicated outputs inside a batch are detected automatically, and only the affected segments are retranslated. A number explained by the segment's own source (such as `1.2 million` rendered as `120万`) is no longer mistaken for a misalignment that blocks export.
- **Fresh review receipts, backfill and adoption guards**: Reviews no longer turn stale right after finishing; full-review mode reconciles each receipt against its own snapshot, backfills missing/stale segments, combines multi-issue semantic proposals into one full candidate before blind review, checks cross-segment closing quotes, and blocks candidates that drop note marks, duplicate an adjacent segment, or introduce new glossary/number conflicts.
- **Numbers, morphology, PDF indexes and false-alarm fixes**:
  - Chinese numerals, German number notation (`1.000`, `2,5`), German dates and common abbreviations, multilingual scale words, spelled-out minus signs, and sentence-final numbers directly before a full stop (such as `1997.`) are handled accurately.
  - URLs inside notes containing a name or title, lowercase quoted affixes, and parenthetical source glosses after question-mark titles no longer trigger false alarms.
  - Inflected terms (such as *making* and *writing*) match again, multi-column PDF index continuations and reflow PDF superscript note marks are preserved, and batch term replacements can be undone straight from the notification bar.
- **Rare crash when switching theme or reading font**: Fixed.
- **Resume compatibility**: Jobs started before 0.9.2 keep their original request policy when resumed.

### Upgrading
- From 0.9.0.1 the app can update itself in one click (the Windows portable ZIP still needs a manual download). Quit Folith and back up the whole data folder first.
- New decision-memory fields include round-trip backup protection against older versions, but repeatedly downgrading on the same data folder is still not recommended.

### Known limitations
- **Automatic review does not replace human proofreading**: Some misread words may go unnoticed; read the translation through before publishing.
- **Unregistered names are not checked for consistency**: If the term step did not pick up a name, differing translations of it are not flagged. Add important names to the glossary before you start.
- **Dialogue punctuation may be mixed**: When the source introduces dialogue with dashes, a translation may mix quotation marks and dashes within one book, and occasionally miss one of a pair of quotation marks.
- **EPUB note links and inline formatting**: Links between the text and its notes, as well as italics and bold, may be lost in exported EPUB files; improvements are planned for 0.9.3.
- **No automatic second repair pass**: If a repair attempt is rejected, no second repair is triggered automatically.
- **Specific numeric and repetition boundaries**: German clock times and text repeated across paragraphs are not yet handled specifically.
- **Deferred items**: A post-draft cross-paragraph semantic retrospective pass is not included in this release, and the real-book capability evaluation baseline is still pending, so these notes make no quantitative claim of overall translation quality gain.
- Unresolved known limitations listed in the [0.9.1 release notes](https://github.com/xueyang-dev/Folith/blob/v0.9.2/docs/release-notes-0.9.1.md) and [0.9.0 release notes](https://github.com/xueyang-dev/Folith/blob/v0.9.2/docs/release-notes-0.9.0.md) still apply.

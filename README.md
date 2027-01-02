<div align="center">

<img src="folith/resources/brand/folith-lockup.png" alt="Folith · 译页" width="640" />

# Make every creation global.

**Open-source, AI-native translation workspace for long documents.**

Understand the whole document. Translate with context. Review with control. Deliver with confidence.

[**Website (folith.de)**](https://folith.de) · [**Download Folith**](https://github.com/xueyang-dev/Folith/releases/latest) · [Get started](#-quick-start) · [Watch the demo](https://github.com/user-attachments/assets/4861f16e-bd8b-4e9f-8b5f-c5fdb9340c5a)

[![Website](https://img.shields.io/badge/Website-folith.de-0052fe)](https://folith.de) [![Latest Release](https://img.shields.io/github/v/release/xueyang-dev/Folith?label=Release&color=0052fe)](https://github.com/xueyang-dev/Folith/releases/latest) [![DOI](https://img.shields.io/badge/DOI-10.5281%2Fzenodo.25162975-0052fe)](https://doi.org/10.5281/zenodo.25162975) ![Windows x64](https://img.shields.io/badge/Windows-x64-lightgrey) ![macOS 15.8.2+ Apple Silicon](https://img.shields.io/badge/macOS-15.8.2%2B%20Apple%20Silicon-lightgrey) <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-green" alt="MIT License"></a>

<strong>English</strong> · <a href="README.zh-CN.md">简体中文</a> · <a href="README.ru.md">Русский</a> · <a href="README.es.md">Español</a>

</div>

---

**Why Folith?**

Long documents need more than sentence-by-sentence translation. A name introduced in chapter two should still be translated consistently in chapter nine — and your edits should stay yours.

| Understand the whole | Stay consistent | Stay in control |
| :--- | :--- | :--- |
| Build document-wide context before translation. | Reuse terminology and translation memory within a project. | Review suggestions before applying changes and produce traceable deliverables. |

Folith brings **document preparation, model-assisted translation, human review, and delivery** into a continuous desktop workflow. It starts with books, research works, and other long-form documents, with a broader vision for content localization.

> English is the default landing page; the [Simplified Chinese README](README.zh-CN.md) remains the maintained editorial source. If they differ, the Chinese version takes precedence. The app defaults to Simplified Chinese; English interface labels below are from an experimental locale.

**Folith · 译页** (Folith, "translated pages") is a desktop translation workbench for books, white papers, academic monographs and other long documents. It is open source, local-first, and runs on Windows and macOS. It treats a document as one complete job: import a PDF / DOCX / EPUB / TXT / Markdown file (scans included), read the whole text first and build a profile and glossary, then translate in batches with context. An independent reviewer checks every segment and you make each call. Once the delivery gate passes, Folith creates a traceable delivery package.

---

## 🎬 Folith in one minute

https://github.com/user-attachments/assets/4861f16e-bd8b-4e9f-8b5f-c5fdb9340c5a

One book, from import through translation, term changes and consistency repair to delivery, in about a minute. This is a real screen recording of the Folith client translating the opening chapters of *Around the World in Eighty Days*, a public-domain book, from French to English; waiting time is cut, and no real user files are shown. The office scene is the [Folio Editorial Studio](#folio-editorial-studio-optional-view), an optional view.

---

## 🚀 Installation

All desktop packages are available from the [Folith website (folith.de)](https://folith.de) and the [latest GitHub release](https://github.com/xueyang-dev/Folith/releases/latest) page; `<version>` in the file names below is that release's version number. The release page also publishes `SHA256SUMS.txt` for checking your download. This confirms the file is intact and unmodified; it is not a signature.

### macOS desktop client

Download `Folith-Qt-<version>-macos-arm64.dmg`, open it and drag Folith into Applications.

- Requirements: macOS 15.8.2 or later on Apple silicon (M-series). Intel Macs are not supported.
- The package is unsigned and not notarized, so macOS blocks it at first. Open Folith once and dismiss the warning, then go to System Settings → Privacy & Security, scroll to Security, click **Open Anyway** (some versions show **Open** first) and enter your login password. The button stays for about an hour. **Do not** turn Gatekeeper off globally.
- Tesseract (English, Simplified Chinese, Arabic) is bundled, so there is nothing else to install.
- Verify (optional): run `shasum -a 256 Folith-Qt-<version>-macos-arm64.dmg` in Terminal and compare it with `SHA256SUMS.txt`.
- After launching, add a model connection in Settings (see Quick start below).

### Windows x64 desktop client

- **Installer (recommended):** `Folith-Setup-<version>-windows-x64.exe`. Run it, choose a folder, and launch Folith from the Start menu. It installs for the current user only and does not require administrator rights. Uninstalling removes the app only; tasks, terms, memory and settings stay in `%LOCALAPPDATA%\Folith`.
- **Portable:** `Folith-Qt-<version>-windows-x64.zip`. Right-click → Extract All, keep the extracted `Folith` folder together, and run `Folith\Folith.exe`. Do not run it from inside the ZIP preview.

No Python, Git or developer tools are needed. Tesseract (English, Simplified Chinese, Arabic) is bundled; PaddleOCR and LibreOffice are not. Windows 11 x64 is the main target; Windows 10 x64 is an unverified compatibility target, and there is no ARM64 build.

The Windows build is unsigned. SmartScreen may warn on first launch: check the SHA-256 checksum, then choose **More info → Run anyway**. Do not disable Windows security globally.

### Run from source (developers)

```bash
git clone https://github.com/xueyang-dev/Folith.git
cd Folith
python -m pip install -e ".[gui]"
python -m folith.qt
```

Requires Python 3.10+. For the CLI only, install with `python -m pip install -e .` (without PySide6); the desktop client needs the `gui` extra (`pip install -e ".[gui]"`), which includes PySide6. Optionally install [Tesseract OCR](https://github.com/tesseract-ocr/tesseract) to locate the lines of scanned pages. Without it, scanned pages go entirely to the vision model.

### Python package (for developers)

The package `foliothread` exists on PyPI (the code module is `folith`), but it is **not the recommended way to get the app**. PyPI still carries the 0.6.0 package with the legacy Streamlit UI; it is not updated alongside GitHub releases, and `folith` there does not start the desktop client. Use the macOS / Windows packages above or run from source.

---

## ⚡ Quick Start

1. **Add a model connection**: open Settings → Model, press Add connection, choose a provider, enter the API key and model name, then press Test and save; the connection is saved only after the test passes.
2. **Import a document**: in the task library press Import, or drop in a PDF / DOCX / EPUB / TXT / Markdown file.
3. **Pick a mode**: on the prepare page choose Fast, Standard or Thorough. Each card shows roughly how many calls and how much time this document needs.
4. **Translate and review**: press Start translation. When it finishes, check it segment by segment in the workbench, then handle the listed issues on the Review page.
5. **Create the delivery**: once the issues are resolved and the gate passes, press Create delivery on the Deliver page to get the translation, bilingual copy, glossary and delivery manifest. Translation memory and other formats can be ticked on the prepare page. A created version never changes; later edits are saved as the next version.

---

## 🤖 Command line and AI agents

Folith ships a command line (`folith`) so an AI agent, or a script, can run translation tasks for you. It uses the same data folder and saved connections as the desktop client, and stops whenever a decision needs a person.

**With an AI agent.** Give the agent [`skills/folith-cli/SKILL.md`](skills/folith-cli/SKILL.md), then ask in one sentence, e.g. "Translate book.epub into Simplified Chinese with Folith and tell me the progress and usage." The agent previews the plan, starts the task, reports progress and usage, and hands back anything that needs you.

**Common commands** (run `folith --help` or `folith schema --json` for the full list):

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

It also covers `init` (set up the data folder), `run --detach` with `pause` / `cancel` / `retry` / `watch` / `logs`, `run --pages` for PDF page ranges, `export --format` and `snapshots`, `jobs` search and `projects`, read-only `segments` / `findings` / `names` / `validate` / `glossary` / `tm` / `style`, and `propose` / `candidates` to submit changes as candidates for a person to approve in the desktop client.

New in 0.9.0: `consistency` writes a whole-book consistency report, `bible preview` shows which segments a change of name would affect, and `approval` submits, approves or rejects a Book Bible work order. `bible apply`, `approval approve` and `approval reject` run only when a person adds `--confirm`.

New in 0.9.1: `batch plan` / `run` / `resume` translate a folder of books one by one; `--max-calls` and `--max-tokens` cap a task's usage (also settable in the desktop client), and work already translated is kept when the cap is reached.

New in 0.9.3: `folith run --ocr-mode auto|force|off --ocr-engine auto|tesseract|paddle|online` selects the OCR mode and engine for scanned documents (recorded in the task configuration and the dry-run plan); `--source` sets the default OCR language to the declared source language.

**MCP access for AI agents (new in 0.9.1).** `folith mcp serve` lets a local MCP client read the projects you authorise, submit suggestions for you to review, and export review copies. It is **off by default**, and you switch it on **project by project** in Settings › CLI & MCP. What the agent reads may be sent to its own servers. See the [setup guide](docs/agent-access.md) (in Chinese); it has been checked with a local script, not yet in Claude Desktop, Cursor or Cherry Studio.

- Exit codes: `0` done · `3` stopped for a human decision or blocked by Privacy Mode · `4` interrupted or timed out (the task is kept and can be resumed with `folith resume`) · `5` export not ready.
- Accepting translations, accepting risks and creating a delivery stay in the desktop client; the CLI only reports the `gui:` link to open.
- From 0.9.1 the desktop packages include the command line: the Windows installer adds `folith` to your terminal, and on macOS you install it from Settings › CLI & MCP (earlier versions need a [source install](#run-from-source-developers)). A local gateway that forwards to a cloud model (for example a relay on `127.0.0.1`) is not "offline": mark that connection as forwarding to the cloud.

---

## 📸 Screenshots

### Task library
Tasks are shown as covers with their current status and segment count. The sidebar filters by running, ready to deliver, delivered and with errors; you can also filter by project, search, or switch to a list. An interrupted task can be continued after you open it.

<p align="center">
  <img src="docs/assets/qt-01-tasks.en.png" alt="Folith task library" width="1000">
</p>

### Projects: termbase and translation memory
The termbase and translation memory are kept per project. Confirmed terms are used automatically in new tasks; sentence pairs that pass review enter the project's translation memory and never leak into unrelated projects. Each project can also have its own style guide. Translation judgments keep the concept translations you confirmed, with your reasons, so the next book in the project can reuse them. XLSX / TBX / TMX import and export are supported.

<p align="center">
  <img src="docs/assets/qt-02-projects.en.png" alt="Folith project termbase" width="1000">
</p>

### Settings: model connections
Add connections under Settings → Model, and pick which one is used for translation, review and vision.

<p align="center">
  <img src="docs/assets/qt-07-settings.en.png" alt="Folith settings: model connections" width="800">
</p>

### Preparing a task
After import, the prepare page lets you pick the source and target language and a translation mode; each mode card shows the expected calls and time. You also choose the chapters to translate, the project, the translation style, the termbase and the files to deliver here. Options you rarely change are under Advanced settings: translation workflow, segmentation, batch size (1,200 to 8,000 characters), concurrency, usage cap and how scanned pages are recognized.

<p align="center">
  <img src="docs/assets/qt-06-prepare.en.png" alt="Folith prepare page" width="1000">
</p>

### Translation workbench
Source and translation side by side, segment by segment; source text can be selected and copied directly. The step bar at the top shows Prepare → Translation → Review → Delivery. The right-hand panel offers actions for the current segment: review, comment, re-translate, re-translate on instruction, ask a question, add to the termbase, annotate. For PDF tasks you can open the original page; selecting a segment locates and highlights it there. For DOCX, EPUB, TXT and Markdown sources the same entry shows the source context (heading path, chapter or line number, plus neighbouring paragraphs) with the matching block highlighted.

<p align="center">
  <img src="docs/assets/qt-03-workbench.en.png" alt="Folith translation workbench" width="1000">
</p>

### Folio Editorial Studio (optional view)
See the progress of a book by role: Brief, Terms, Translator, Reviewers and Delivery each have a seat, so you can tell at a glance how far the work is and where it is stuck. Select a role to see its current content and next step on the right. Choose Editorial Studio under Settings → General → Workspace; it applies the next time you open a task. The workbench remains the default.

<p align="center">
  <img src="docs/assets/qt-08-studio.en.png" alt="Folio Editorial Studio in Folith" width="1000">
</p>

### Delivery gate
While untranslated or unreviewed segments or blocking issues remain, delivery is stopped and each reason is listed with a link to the segments concerned. You can still export a working copy of the current translation.

<p align="center">
  <img src="docs/assets/qt-04-delivery-gate.en.png" alt="Folith delivery gate" width="1000">
</p>

### Creating the delivery
The Deliver page shows a thumbnail of every file to be created, so formats and contents are easy to tell apart. After review, the result becomes an immutable delivery version with a manifest. PDF, EPUB, TMX, TBX and JSONL can be generated afterwards from the finished translation without translating again.

<p align="center">
  <img src="docs/assets/qt-05-delivery-ready.en.png" alt="Creating a delivery in Folith" width="1000">
</p>

> Screenshots are generated by `scripts/qt_showcase_screenshots.py` from synthetic demo documents; they contain no real user files.

---

## ✨ Features

| Stage | What happens |
| :--- | :--- |
| **Prepare** | Extract segments and drop noise such as headers and footers; scanned pages are read by the vision model, and local Tesseract only supplies the position of each line; build a document profile and term candidates, and bring in project terms and translation memory |
| **Translate** | Batches by mode (Fast / Standard / Thorough), each carrying surrounding context and locked terms; progress is saved continuously and can be paused and resumed |
| **Review** | A separate reviewer model checks each segment against the source and can see neighbouring translations; edit by hand, re-translate on instruction, ask about a segment; re-translations and review suggestions arrive as candidates that you accept or discard; edited segments are reviewed again |
| **Deliver** | The gate verifies completeness and blocking issues; create an immutable version; export translation, bilingual copy, terms, memory and manifest |


<p align="center">
  <img src="docs/assets/folith-workflow-en.svg" alt="Folith workflow: Prepare → Translate → Review → Deliver" width="1000">
</p>

- **📚 Long-document import and incremental updates**: PDF / DOCX / EPUB (no DRM) / TXT / Markdown; virtualized workbench table for large manuscripts, and incremental re-translation when the source file changes so you do not have to rerun the whole book.
- **🧠 Whole-book context**: a document profile (with adaptive sampling for long documents) and term extraction come first, so pronouns, abbreviations and terms line up across pages.
- **📖 Book Bible**: people, places, terms and concepts across the whole book in one list, where you accept candidates and change translations; auto-locked entries are labelled separately. Relationships and forms of address are passed to the translation prompt. Open it from the Terms panel in the workbench.
- **🧭 Whole-book consistency report and repair**: finds different renderings of the same name or term; you preview and confirm before anything is changed.
- **🗂️ Decision memory**: a concept can keep several translations, each tied to its context and with the reason recorded; when you start the next book in the project, you tick which ones to reuse. Edits you make repeatedly become style-rule candidates, added to the project only after you confirm them.
- **💎 Project-level language assets and concordance**: locked terms are injected into every request with controlled inflection matching and output-side enforcement; translation memory and bilingual concordance search stay scoped per project; the project style guide goes into the translation and review prompts and has its own checks; identical-source propagation lets you preview and apply updates in one action.
- **🔍 Independent review, AI explain and cross-segment checks**: review is done by a separate model, not the translator grading itself; segments are batched by sentence so one sentence is never split. The workbench table displays row-level QA markers, and the review panel offers on-demand read-only AI explain (using linked entities and decision history without editing text). Issues are graded by category and severity, and only blocking ones stop delivery.
- **🛡️ Protected translations**: re-translations and review suggestions are shown as candidates next to the current text and a diff, and replace it only when you accept; batch replacement skips manually edited or manually confirmed translations by default; locked segments stay read-only and can be explicitly unlocked when needed. Review decisions (issue confirmed, confirmed fixed, keep current translation) are recorded separately from text edits.
- **🧾 Auditable and resumable**: manual edits are recorded faithfully and re-reviewed before being accepted; a review decision enters the project translation memory only after it has been saved; task state is saved continuously, so an interrupted task resumes from the last completed batch.
- **📍 Source location**: for PDF tasks the workbench shows the original page and highlights the selected segment, so scans can be checked line by line; for DOCX, EPUB, TXT and Markdown it highlights the segment in its source context (no original styling).
- **📦 Traceable delivery**: translation-only DOCX, bilingual DOCX, EPUB (plus bilingual EPUB, off by default), PDF, glossary, TMX, TBX, JSONL and a `delivery_manifest.json`; a created version cannot be modified.
- **🔐 Zero-egress privacy mode**: optionally restrict network access to loopback local endpoints (`127.0.0.1` / `::1` / `localhost`) and block all remote model calls and online update checks.
- **🎓 Academic mode** (off by default): exports the translation process, case comparisons and reflections as a practice report, for settings such as MTI (translation master's) assessment.

"Agentic" here means specifically: an independent reviewer role, re-translating a segment on your instruction, and asking the model about a segment. It does not change your document on its own; every change is confirmed by you and recorded.

---

## 🌍 Languages, formats and scale

| | Supported |
| :--- | :--- |
| **Import** | PDF (including scans) / DOCX / EPUB (no DRM) / TXT / Markdown; up to 512 MB per file, split larger documents before importing |
| **Delivery files** | Translation-only DOCX, bilingual DOCX, reflowable EPUB (plus bilingual EPUB `bilingual.epub`, off by default), PDF (the layout-preserving PDF applies to PDF sources only), original-format DOCX (DOCX sources only, off by default), glossary, TMX, TBX, JSONL, the `delivery_manifest.json` manifest |
| **Language assets** | Glossary and translation memory: XLSX, CSV, TBX (V2), TMX (1.4) import and export; JSONL (`.ttb` / `.sdltb` are not read or written) |
| **Source language** | Auto-detect, or pick one of 21: English, 简体中文, 繁体中文, 日本語, 한국어, Deutsch, Français, Español, Italiano, Português, Русский, Nederlands, Polski, Українська, Tiếng Việt, Türkçe, العربية, فارسی, עברית, اردو, ئۇيغۇرچە |
| **Target language** | 21: 简体中文, 繁体中文, English, 日本語, 한국어, Deutsch, Français, Español, Русский, Português, Italiano, Nederlands, Polski, Українська, Tiếng Việt, Türkçe, العربية, فارسی, עברית, اردو, ئۇيغۇرچە |

The source language also guides line positioning on scanned pages (the bundled Tesseract only ships English, Simplified Chinese and Arabic language data; missing packs fail explicitly rather than falling back silently to English). See [Translation language support and validation specification](docs/translation-languages.md) for details. No speed or scale benchmarks are published, and there is no promise about time or cost at any page count: quality and time depend on the document and the model you choose. For each document the prepare page estimates calls, input tokens and time for the three modes; rely on that, and for a given language pair try a short sample chapter first.

> **Language validation scope:** These are selectable catalog entries. Added language pairs have not completed real-model translation, independent review, or reader-quality acceptance; #10 remains open. Component tests are not quality sign-off.

---

## ⚙️ Models and providers

- **Built-in presets**: OpenAI, Gemini, DeepSeek, OpenRouter, SiliconFlow, Moonshot / Kimi, Zhipu / GLM, Qwen / DashScope, OpenCode Go.
- **Local models and custom gateways**: direct connection to local **Ollama** and **LM Studio** (no manual base URL needed), plus vLLM or any OpenAI-compatible gateway.
- **Several connections and per-role reasoning effort**: translation, review and vision can each use a different saved connection with per-role reasoning effort for supported reasoning models (such as DeepSeek-R1 and OpenAI o-series, tunable or turned off); the vision connection is only validated when a task contains scanned pages.
- **Model catalog**: OpenAI-compatible providers and Gemini can fetch the list of available models; whether a model actually works is decided by Test and save.

---

## 🔒 Privacy and data

- **Zero-egress privacy mode**: when enabled in Settings, Folith allows only loopback local endpoints (`127.0.0.1` / `::1` / `localhost`) and blocks all remote model calls and online update checks. The "fully local" indicator is based on actual call counts and is cleared if privacy mode is turned off mid-task. A local gateway that forwards to the cloud must be marked "Local gateway · forwards to cloud" in its connection; otherwise privacy mode does not block it.
- **Who receives what**: in standard mode, document text and scanned page images are sent to the model provider(s) **you configure**, and are handled under their privacy terms. Read-only AI explain in the review panel sends only allowlisted fields (source, translation, issue type and evidence summary) and does not write results into deliverables. Make sure you are allowed to process the document that way.
- **Nothing else is uploaded**: the app itself has no telemetry, analytics or accounts. Apart from model providers, the only external network request is checking GitHub Releases for the latest version info (an optional background check on startup that can be turned off in Settings and is skipped in privacy mode, or triggered manually via Check for Updates); an update is downloaded from GitHub only after you choose it or turn on automatic download (Windows), and no document data is sent.
- **Data stays on your machine**: tasks, terms, translation memory and settings live in the local data directory — macOS: `~/Library/Application Support/Folith/data`; Windows: `%LOCALAPPDATA%\Folith\data`.
- **How API keys are stored**: in a local JSON config file inside the data directory (permissions 0600, readable only by the current user). They are **not** in the system keychain and are not otherwise encrypted. Full-data backups exclude connection credential files by default; do not sync the data directory to shared locations or share it with others. See the [privacy notice](https://folith.de/privacy/) on the website.

---

## 💰 Cost

Folith itself is free and open source. The model calls made while translating are billed by your provider to you, using your own API key. The prepare page estimates calls, input tokens and time for each of Fast / Standard / Thorough so you can compare before starting. The estimate is a guide; actual usage depends on the document and the model. The Book Bible makes prompts longer, so input tokens can be higher than in 0.8.9.

---

## ⚠️ Known limitations

- Smart QA triage is experimental and off by default.
- Bilingual file interoperability (XLIFF 1.2 safe round-trip, and restricted XLIFF 2.0 / SDLXLIFF / MQXLIFF handling on synthetic fixtures and public vendor sample sets) has not been round-trip tested in Trados Studio or memoQ desktop clients and has not undergone real-translator trials (deferred to pre-1.0); `.ttb` / `.sdltb` files are not read or written. See the [support boundary statement](docs/v0.9.0-acceptance/support-boundary.md) (in Chinese).
- The macOS package supports Apple silicon and macOS 15.8.2 or later only; it is unsigned and not notarized.
- The Windows package is unsigned; compatibility with Windows 10 x64, ARM64 Windows and clean virtual machines has not been verified.
- Some manual acceptance items for the final packages (native file panels, Chinese input method, sleep / wake, first-launch approval, a real model service and so on) may only be completed after publication; what each release has and has not verified is recorded in the [release notes](docs/release-notes-0.9.2.1.md) (in Chinese) for the release in question.
- EPUB files with DRM are not supported; bilingual EPUB (`bilingual.epub`) is off by default; tick it on the prepare page when you need it.
- Images inside tables and text boxes are not kept in the translated DOCX; the bilingual DOCX contains no images.
- By default output is newly generated files, not written back into the original DOCX layout. For DOCX sources you can switch on "Original-format translation" in the delivery options (`original_format.docx`): it writes the translation into the original file, keeping styles, tables, footnotes, headers and footers. Off by default; no native macOS / Windows manual acceptance yet.
- Interface languages other than Simplified Chinese are experimental; a few status texts in the Editorial Studio and the Book Bible still appear in Chinese.
- Large tasks (about 10,000 segments) still pause after a save: a median of about 1.9 s when run from source on Windows. Opening one from the task library takes about 3.5 s.
- The Book Bible does not guarantee more consistent names: small-sample comparisons showed no stable difference.
- Changing a translated name after translation marks every segment whose source contains that entry as must-fix and blocks delivery until you confirm each one on the Review page.
- The right-hand panel of the Editorial Studio can show full local paths, including your computer account name; check before sharing screenshots.
- Scanned pages are recognized by the vision model and can contain errors; check against the original page.
- Automatic review does not replace human proofreading and may miss a misread word; read the translation through before publishing.
- Names the term step did not pick up are not checked for consistency; add important names to the glossary before you start.
- Exported EPUB files may lose the links between the text and its notes, as well as italics and bold; improvements are planned for 0.9.3.

---

## 🌐 Interface languages

The interface is Simplified Chinese by default. English, Español, Русский, العربية, Français, and Deutsch are experimental: the strings are complete, and Arabic full-interface mirroring and RTL exports have passed acceptance (see [Arabic acceptance report](docs/arabic-acceptance-2026-10-26.md)); independent native-speaker reviews for non-Chinese languages remain ongoing. See [Appearance and multilingual boundaries](docs/i18n/README.md).

---

## ❓ FAQ

**macOS blocks the first launch?** The app is unsigned and not notarized. Open it once and dismiss the warning, then go to System Settings → Privacy & Security → Security and click Open Anyway (some versions show Open first), then enter your login password. The button stays for about an hour. Do not turn Gatekeeper off globally.

**Test and save fails?** Check the API key, model name and endpoint. If a system proxy or VPN is on, it may return errors such as 502; try turning it off or exempting the provider's domain. For a custom gateway, make sure it is OpenAI-API compatible.

**A scanned page was recognized wrongly?** Recognition is done by the vision model and can be wrong. Compare with the original page in the workbench; you can switch to a stronger vision model by configuring a separate vision connection in Settings, then rescan.

**A task was interrupted?** Progress is saved continuously. Open the task in the library and press Continue translating; it resumes from the last completed batch, and batches that succeeded are not rerun.

**How do I update, uninstall or clear my data?** Folith can check for a new version in the background at startup and show a notice in the sidebar (turn it off in Settings; skipped in privacy mode), or you can press Check for Updates at any time. From 0.9.0.1 on, the macOS app and the installed Windows version download, verify, install and reopen by themselves after one click. Versions 0.9.0 and earlier, and the Windows portable ZIP, need the new package from [folith.de](https://folith.de) or the [GitHub release page](https://github.com/xueyang-dev/Folith/releases/latest): on macOS, drag it into Applications to replace the old version; on Windows, run the new installer. Tasks and settings are kept.

Before upgrading, quit Folith and back up the whole data folder (see Privacy and data for its location). In 0.8.9 and earlier, a save could overwrite a translation memory file that was temporarily unreadable, so we recommend upgrading to the latest version; going back to an older version afterwards is not recommended. Before uninstalling or deleting anything, export the translations and TMX / TBX you want to keep.

- macOS: dragging `Folith.app` to the Trash removes only the app; tasks and settings stay. To remove everything, quit the app and delete `~/Library/Application Support/Folith`, `~/Library/Logs/Folith` and `~/Library/Preferences/com.folith.QtDesktop.plist`.
- Windows: uninstalling the installer version from Settings → Apps, or deleting the portable folder, removes only the app. To remove everything, quit the app and delete `%LOCALAPPDATA%\Folith`.

### Feedback

- Website: [folith.de](https://folith.de)
- Bugs and suggestions: [GitHub Issues](https://github.com/xueyang-dev/Folith/issues)
- Email: xydev@outlook.sa (also reachable from Settings in the app)

---

## 🗺️ Roadmap

**Available today**: a native Qt desktop client (Windows x64 installer / portable, macOS on Apple silicon); PDF (including scans) / DOCX / EPUB / TXT / Markdown import with incremental re-translation on source updates; virtualized table for large manuscripts; the vision model as the primary reader of scanned pages; per-project terms, translation memory and bilingual concordance search; zero-egress privacy mode and direct local Ollama / LM Studio connections; multiple model connections with per-role reasoning effort; cross-segment review, row-level QA markers and read-only AI explain; identical-source propagation; candidate previews that protect human translations; source location; the delivery gate and immutable delivery versions; the Folio Editorial Studio; the Book Bible, consistency report and project style guide; decision memory and style-rule candidates; the command line and MCP access; in-app updates. See the [Changelog](CHANGELOG.md) for what changed in each release.

**Next**:

- [x] The command line bundled with the desktop packages, and MCP access for AI agents (0.9.1)
- [x] Decision memory: context-specific term choices and style rules carried over to the next book in a project (0.9.2)
- [ ] Learning a translator's style from their past translations and using it in new books (planned for 0.9.3)
- [ ] EPUB note links, italics and bold kept, and more e-book formats for import (planned for 0.9.3)
- [ ] Code signing and notarization
- [ ] Acceptance on more Windows versions and a clean VM
- [ ] Desktop round-trip verification in Trados Studio / memoQ and real-translator trials for bilingual CAT interop (pre-1.0)
- [ ] Native macOS / Windows manual acceptance for original-format DOCX write-back (built in, off by default)
- [ ] Fuzzy translation-memory matching in translation prompts and quality acceptance
- [x] Incremental re-translation when source documents change

---

## 📖 Documentation

(Most repository documents are in Chinese.)

- [Official website (folith.de)](https://folith.de) · [Online Quick Start](https://folith.de/guide/) · [Privacy notice](https://folith.de/privacy/)
- [Latest release notes (v0.9.2.1)](docs/release-notes-0.9.2.1.md)
- [Support boundary statement for bilingual files](docs/v0.9.0-acceptance/support-boundary.md)
- [Release plan](docs/release-plan.md)
- [Projects and long-term memory](docs/project-memory.md)
- [TBX and Trados Studio 2026 `.ttb` compatibility (Chinese)](docs/tbx-trados-ttb-compatibility.md)
- [Translated EPUB / DOCX export](docs/epub-export.md)
- [OCR and vision reading](docs/ocr-subsystem.md)
- [Architecture and capability boundaries](docs/architecture-boundaries.md)
- [Intelligent QA triage design (v0.8.1 planning, English)](docs/qa-triage-v0.8.1.md)
- [Changelog](CHANGELOG.md)
- [Contributing](CONTRIBUTING.md) (Chinese)

---

## 📄 License

Released under the [MIT License](LICENSE).

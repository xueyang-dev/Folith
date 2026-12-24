# Folith 应用内更新

跟踪：[Issue #161](https://github.com/xueyang-dev/Folith/issues/161)。0.9.0 及更早版本需手动安装一次 0.9.0.1；之后由客户端完成下载和安装。首版采用全量更新，不后台强制下载/安装。

## 客户端

关于 → 检查更新 → 阅读更新说明 → 下载更新（进度、取消、失败重试）→ 重启并更新。Windows 的状态由主窗口持有，关闭设置页再打开不会丢失下载。关闭应用时下载可能中断，下次重新下载。

安装必须通过现有正常退出路径：先落盘编辑，再停止活跃任务、等待写入操作。取消退出、保存失败、只能强制退出时都不安装，下载包保留在缓存供本次会话重试。任务/术语库/TM/配置目录不参与覆盖。源码运行、便携版 ZIP、未配置签名公钥的构建保留手动下载入口。

Windows 仅支持已安装的 frozen x64 构建。NSIS 从已登记的每用户目录升级，无需管理员。助手从系统 PowerShell 启动并隐藏窗口，等待主进程退出；校验 SHA-256、检查空间，备份程序，调用 NSIS `/S /D=原路径`，检查退出码及安装后 EXE ProductVersion，再打开新版并传入原有效数据/日志路径。数据或日志在程序目录内时拒绝自动安装。

安装退出失败、版本不符会恢复原程序并打开它。`日志目录/update.log` 和 `update-result.json` 记录结果。备份为安装目录的同级 `<Folith>.update-backup`；新版成功构建并显示窗口后，后台确认结果并删除该备份。进程启动成功不等于应用健康，未收到窗口启动确认时保留备份，阻止下一次覆盖它。

断电/系统重启、安装助手被终止、新版无法启动时不承诺自动恢复：退出全部 Folith，保留失败程序目录作为诊断，把同级 `.update-backup` 还原为原安装目录，再启动。不要在尚未检查时删除备份。普通安装失败的恢复无需用户操作。对应用内发生的用户数据格式迁移，本更新器不执行逆迁移。

## 签名密钥

两个平台共用一把 Ed25519 密钥：Windows 用它签更新清单，macOS 的 Sparkle 用它校验 DMG。

- 公钥：`folith/resources/update-public-key.txt`，随安装包发布，是客户端唯一信任的来源。发布后必须保持不变；换钥只能由旧钥签名的版本迁移。
- 私钥：GitHub `release` 环境的 secret `FOLITH_UPDATE_PRIVATE_KEY`，该环境只允许 `v*` 标签使用。维护者另存一份离线备份。**私钥丢失后，已安装的版本再也收不到应用内更新。** 私钥不得入库、写进日志或放进发行包。

首次设置由维护者运行一次：

```sh
bash scripts/setup_update_key.sh
```

它在仓库外生成私钥、存入 GitHub `release` 环境，并把公钥写进仓库；不打印私钥，也不覆盖已有的密钥。签名工具会核对私钥与仓库里的公钥，不一致就停止。

## 发布

推送 `v*` 标签后，Release Validation 构建安装包，再由 `Signed in-app update feed` 作业对**同一批产物**签名，得到 `folith-update-feed`：

- `appcast.xml`（macOS，指向 `Folith-Qt-X-macos-arm64.dmg`）
- `folith-update-windows-x64.json` 与 `.json.sig`（Windows，指向 NSIS 安装包）

这三个文件与安装包、`SHA256SUMS.txt` 一起上传到同一个 `vX` Release。缺少任何一个，对应平台的旧版本就看不到或装不了更新；没有这个作业的成功结果，标签不可发布。上传后不得替换安装包，否则签名失效。

更新签名验证来源与完整性；它不等于 Apple 公证或 Windows Authenticode，目前两者都没有配置。

## macOS 打包

`scripts/fetch_sparkle.sh` 下载固定版本并核对 SHA-256 的 Sparkle 2。设置 `FOLITH_SPARKLE_FRAMEWORK` 后，`scripts/build_qt_desktop.sh` 会嵌入 framework、编译 `FolithUpdater.m`、写入 Info.plist，并重新做 ad-hoc 签名（修改过的 bundle 必须重签，否则 Sparkle 拒绝安装）。CFBundleVersion 使用发布版本。没有 Sparkle 的开发构建保留手动下载入口。

Sparkle 要重启时，delegate 延迟安装，先走 Folith 的正常退出（保存编辑、停止任务），完成后才继续；取消退出后，下次检查会再次提供。

以后取得 Developer ID 时，`scripts/prepare_macos_update.py` 负责签名、公证和 staple。

## 验证边界

共享 Qt CI 固定使用 Sparkle 2.10.0，下载 SHA-256 为 `c2bf58aa8387266ac179357b1415d6f2635f044da8be41042af32425dae6da0c`（官方 Release asset digest）。macOS runner 实际编译并加载桥接库；该检查不启动升级，不替代签名发行包验收。

- 自动化：发布工具与客户端协议、签名/版本/平台/架构、截断/损坏/超长下载、取消/重试、Qt 状态与退出边界。
- Windows 原生助手：用临时编译的原生 EXE 驱动真实 PowerShell，覆盖空格路径、成功升级/重启、安装失败恢复、版本不符恢复和损坏包拒绝，不修改真实安装或注册表。
- 生产 NSIS 脚本联调：用临时应用载荷编译实际安装器逻辑，只隔离注册表/快捷方式名称，经过真实助手执行静默升级和重启，验证用户数据保留，并清理临时注册。
- 真实升级：`In-app Update Upgrade` 工作流在干净的 macOS 和 Windows 机器上，用一次性密钥构建新旧两个完整安装包，点击应用内按钮升级；先提供损坏的包并确认被拒绝，再确认新版在原位置运行、用户文件不变。更新相关代码的 PR 和每个版本标签都会运行。
- 不覆盖：断电或强杀安装助手后的恢复、磁盘空间不足、公证。

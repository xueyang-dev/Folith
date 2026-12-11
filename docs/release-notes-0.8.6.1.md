# Folith 0.8.6.1 发布说明

状态：**候选，未发布**。

本热修复版本基于 `v0.8.6`，修复 macOS 安装包在「设置 → 关于 → 检查更新」中因随包 Python/OpenSSL 默认 CA 证书路径不存在而导致的 HTTPS 证书校验失败（`SSL: CERTIFICATE_VERIFY_FAILED`）问题：应用内 `urllib` 共享出网入口现改为优先使用随包内置的 `certifi` CA 证书包，并在不可用时静默回退到系统默认 SSL 上下文，不改变隐私模式拦截与自定义 `opener` 行为。

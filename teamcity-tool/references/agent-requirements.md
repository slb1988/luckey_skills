# 允许多台 Agent、Windows 路由与构建机前置条件

To allow exactly several named agents, use one `teamcity.agent.name` `matches` requirement with anchored alternation, e.g. `^(?:WinBuilder1|WinBuilder4)$`. Separate TeamCity requirements are ANDed, so two `equals` requirements cannot express this OR. Replace any existing name requirement rather than stacking another; for versioned settings, make the equivalent Kotlin DSL change (`requirements { matches(...) }`) so a UI-only edit is not overwritten.

PLN 的 Win64 AI Review 使用专属 `TaskBuildUEWindows` 与 `TaskAiReview` 收窄 Windows/WinBuilder 路由，
不需要历史 Linux 交叉编译方案的 `env.LINUX_MULTIARCH_ROOT`。共享 Sync/Unshelve 保持通用；
CodeGraph 的 Linux 编译链独立保留。同机组靠 snapshot 边取兼容性交集，不给共享节点追加专属能力门。

构建机跑真实 Pi_Agent_Review 的两个逐机环境前置（WinBuilder3 当时两者都缺）：① 本机配置 A2A token；② 经 VPN 直连 Memory Hub `http://10.77.77.6:9287`（VPN-only，无域名/中转/公网兜底）。扩展单测通过 ≠ TC headless agent 内可用——单测不覆盖 token 注入与 VPN 连通，灰度必须逐机实测；兼容机共三台 WinBuilder1/3/4，只验一台不能宣称全可用。

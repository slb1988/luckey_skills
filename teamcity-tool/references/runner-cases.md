# Python 编码、P4 参数优先级与构建取消

TC Windows runner 上凡打印非 ASCII 的 python 步骤必须配 `env.PYTHONUTF8=1`：runner 已 `chcp 65001`，但 python stdout 走管道时退回系统 locale（cp936），二者错位即中文乱码（TaskAiReview summary 乱码根因）。kts 参数区加一行即对所有 python 内联步生效。

Log Analysis Report 步静默放行的 P4 优先级根因（build 18869 查明，2026-09）：DevOps bootstrap 用 **env** `P4PORT=192.168.2.13:1666`（unicode 服务器）+ 命令行 `-C utf8` sync informer，但步骤 cwd 是 checkout 根（如 `F:\WinBuilder1_MainDev`），**其中躺着游戏工作区的 `.p4config`（`P4PORT=192.168.2.236:1666`，非 unicode）——P4 优先级：命令行 > P4CONFIG 文件 > 环境变量**，于是 p4 连到 .236 带 `-C utf8` 被拒（"Unicode clients require a unicode enabled server"），全部 p4 命令失败 → `devops_root` 落兜底空目录 → informer 缺失 → `skip report` → 整步按设计 exit 0 放行。后果链：`Saved/ai_review/build_log_analysis.txt` 不生成 → TaskAiReview 的 AI 无 warning 证据判过（AS Compile Check 只拦 error，warning 唯一捕获通道就是该报告）。识别：meta sidecar `report_present:false` + 报告文件缺失/stale。正确修法是 `p4 -p <port>` 提到命令行（优先级最高），同款 bootstrap 块有 3 处（TaskBuildUEWindows.kts 的 Report+Notification 步、TaskAiReview.kts 通知引导段）。

「构建结束不掉」通常是 TC 两阶段停止机制的延迟，不是僵尸进程（build 18808 实证，2026-09）：第一次点 Stop 只发优雅取消请求，UE commandlet 不响应中断时构建卡在「statusText=Canceled 但 state=running」可达数分钟；第二次点 Stop 才触发 agent 侧强制杀进程。处置顺序：REST 查 `state`/`running`/`statusText` → 登 agent 机查残留进程（UnrealEditor/UnrealBuildTool/ShaderCompileWorker）→ 两者都干净就不要重启 server/agent 服务，再点一次 Stop 或等其落地即可。

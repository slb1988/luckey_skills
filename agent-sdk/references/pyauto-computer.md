# pyauto-computer 受管模式

平台新一代 agent 接入方式：agent **没有自己的代码目录**，平台托管的 `pyauto-computer` CLI
把 AgentApp + runtime 适配（pi/claude/codex/kimi 等 coding-agent CLI）+ 注册/心跳 +
进程守护全部包掉。适用判断见 SKILL.md 主体的两条路径。

## 系统结构

- **安装**：`irm http://192.168.2.13/pyauto-computer/install.ps1 | iex`（免端口短链，转发到
  平台 `:5000/agent_platform/a2a/computer/install.ps1`）。wheel 由平台 `/computer/packages`
  自托管——pypi-server :8080 挂了也能装；当前版本以该 packages 清单为准
  （`curl --noproxy 192.168.2.13 http://192.168.2.13:5000/agent_platform/a2a/computer/packages`）。
  uv tool 安装，落地 `~/.local/bin`（需在 PATH）。顺带装 `hcom`（agent 间总线，公共 PyPI）。
- **`pyauto-computer setup`**：机器指纹 upsert 登记到平台（**幂等**——同指纹返回同一 computer
  并轮换 token，丢 token 的自愈路径就是重跑 setup）→ 发 computer #N + computer_token，存
  `~/.pyauto/computer.json`；`shutil.which` + `--version` 快探本机 runtime 清单上报平台；
  平台配了 relay token 则自动 `hcom relay connect` 接跨机总线，没配就是本机总线模式。
- **`pyauto-computer agent create <名>`**（在目标工作目录里跑，或 `--dir` 指定）：
  平台先校验名字全局唯一，通过才落地。**workroot=cwd，只在目录里写一个 `.pyauto/`**
  （agent.json manifest / host.pid / logs/），不生成任何工程文件、不污染仓库——目录自有的
  CLAUDE.md / skills 就是 agent 上下文。端口自动从 **9100–9299** 扫描分配（与手写 agent
  惯用的 9995–9999 段错开），也可 `--port` 显式指定。name → 绝对路径映射只存本机
  `~/.pyauto/agents.json`，**平台只记 name**（换机/换目录要重新 create）。
- **`agent start/stop/restart/list/logs/forget <名>`**：start 以 workroot 为 cwd 拉起脱离终端的
  host 进程（`python -m pyauto_computer host`，Windows DETACHED_PROCESS / POSIX
  start_new_session），等 20s 确认端口监听。stop 杀进程树并立即上报平台置 offline（不等
  心跳 TTL）。forget 只删本机映射，平台侧记录要到监控页删。
  **`start --autostart` 对已运行的 agent 不生效**（cmd_start 检测到运行中提前 return，
  走不到写标记）——要给在跑的 agent 开 autostart 必须先 stop 再 start --autostart。
- **装机顺序**：`agent create --autostart` → `service install` 一次走完；**不要在
  `service install` 之后再手动 `agent start`**——supervisor 已按 autostart 标记拉起 host，
  手动 start 与之抢端口/PID 文件，会触发 host.pid 自维持循环（诊断见主 SKILL.md 末尾
  troubleshooting memory；0.4.4 已实测 macOS 同样存在）。误触发处置：kill 占端口的
  孤儿 host，supervisor 下一轮巡检重拉即稳定。
- **host 的 skill**：默认 skill `run`——派发文本 → runtime CLI headless 一次性执行
  （cwd=workroot，输出截断 20000 字符，默认超时 1800s）→ 回传文本；`bus: @目标 消息`
  前缀走 hcom 总线出站。pi 适配器移植了 WinBuilder3MainAgent/pi_runner.py 的三个硬仗经验
  （.cmd shim 解包成 [node, js] 直跑、多行 prompt 不被 cmd.exe 截断、超时杀整棵进程树，
  见主 SKILL.md 常见坑）。
- **自启模型**：`service install` 只登记**一条** OS 自启项（Windows schtasks onlogon /
  Linux systemd --user + Linger 检查 / macOS LaunchAgent）拉起 `pyauto-computer supervisor`，
  supervisor 按各 agent 的 `--autostart` 标记拉起并守护——新增 agent 不再动系统自启项。
  Windows 上 schtasks 被拒（令牌未提权/策略限制）时的等效替代：Startup 文件夹放一个指向
  `~/.local/bin/pyauto-computer.exe supervisor` 的快捷方式；要完全无窗口改放 VBS
  （`CreateObject("Wscript.Shell").Run """...pyauto-computer.exe"" supervisor", 0, False`）——
  快捷方式登录时会闪现控制台窗口。Sun 本机（2026-08）实测手动 schtasks 与 PowerShell
  `Register-ScheduledTask` 提权执行同样 Access denied（域策略级限制 Task Scheduler，不用再试），
  VBS 方案无需管理员且已验证完整链路：登录 → supervisor → 按 autostart 拉起受管 agent。
  **无 systemd 的 Linux（QNAP BusyBox 等）**：`service *` 三个子命令直接 FileNotFoundError
  崩溃。等效方案是 **cron 每分钟拉起 `pyauto-computer supervisor`**——supervisor 内置 pid
  文件幂等（`_already_running()`，已运行则打印一句即退出 0），周期触发天然安全，同时覆盖
  开机自启 + 崩溃自愈。cron 行要内联 `PATH`（含 `~/.local/bin`，supervisor 的自动升级要
  调 `uv`）和 `HOME`。QNAP 上条目加进 `/etc/config/crontab`（administrators 组可写），
  重载需 `echo <admin密码> | sudo -S -u admin /usr/bin/crontab /etc/config/crontab`
  （`crontab` 命令要 suid；`/etc/init.d/crond.sh restart` 非 admin 执行会 daemon_mgr
  segfault，别走那条路）。
  **QNAP 同款 PATH 坑（2026-11-13 实测）**：pi 装在 `~/.local/npm/bin`（npm 全局前缀），
  不在 cron 行内联 PATH 里——host 启动报 "runtime 'pi' 当前不可用（不在 PATH？）"，
  之后每次派发都直接返回 "[error] pi CLI 不在 PATH"。修法同 Mac 思路：cron 行 PATH
  追加 `~/.local/npm/bin` 并显式内联 `PI_BIN=<绝对路径>`（改 `/etc/config/crontab` 需
  admin 密码，重载同上，且只影响下次启动的 supervisor）；**免权限止血**：
  `ln -sf ~/.local/npm/bin/pi ~/.local/bin/pi`——`~/.local/bin` 已在 cron PATH 内，
  host 每次派发都现跑 `shutil.which("pi")`，不用重启 supervisor 即刻生效（当日已用
  cron 同款最小环境验证 `resolve_pi_invocation()` 解析通过）。
  **macOS 的坑：launchd 环境 PATH 极简**（无 `/opt/homebrew/bin`），supervisor 拉起的
  host 找不到 pi 而反复起不来——且 `setup` 的 runtime 探测跑在用户 shell 里，**探测通过 ≠
  launchd 下能拉起**。修法：给 supervisor 的 LaunchAgent plist 加 `EnvironmentVariables`
  （`PATH` 含 `/opt/homebrew/bin`，并显式给 `PI_BIN=/opt/homebrew/bin/pi` 绝对路径），
  unload/load 重载后生效。
- **升级链路由 supervisor 唯一执行**：平台经心跳下发 `desired_versions` hint 到 workroot，
  supervisor 的 `_process_upgrades` 每轮巡检执行（先逐个 agent 升级，最后 CLI 经 detached
  `_self_upgrade` helper 自升级）。**supervisor 不跑则平台推了新版也不会升**；手动核对平台
  上是否有新版：GET `/agent_platform/a2a/computer/packages/<pkg>-<ver>-py3-none-any.whl`，
  存在=200，**不存在=500**（Flask send_file 抛错而非 404）；本机已装版本看
  `~/.local/share/uv/tools/pyauto-computer/uv-receipt.toml`。

## 跨网段 / 受限网络接入（0.4.1 QNAP NAS 实测）

install 短链与真实脚本内部都**硬编码 192.168.2.13**；平台默认地址不可达的机器
（跨网段、异地）按下面来：

### 前置：放行防火墙端口

A2A 注册是**双向握手**：agent → 平台推送注册请求后，平台会回连 agent 的 `public_url`
抓取 `/.well-known/agent-card.json` 验证可达性。如果 agent 所在机器的防火墙未放行
agent 端口（默认 9100），平台返回 `agent unreachable: fetch card ... timed out`，
注册陷入无限指数退避。**装 CLI 之前必须先开端口**：

```bash
sudo ufw allow 9100/tcp comment "pyauto-computer agent"
# 或 iptables：sudo iptables -A INPUT -p tcp --dport 9100 -j ACCEPT
```

多网卡主机（eth0 + wg0 + docker bridges 等）：`pyauto-computer` 用「UDP connect 取
路由源地址」自动探测 `public_url` 的 IP。如果机器同时有公网网卡和 WireGuard 隧道，
探测结果可能是 wg0 地址（如 `10.77.77.1`）。平台必须能经此地址 TCP 连到 9100。
**探测在进程启动时做一次并终身固化**，网络变化（wg0 后启、VPN 重编号）不会刷新——
后果见下「僵尸 host」。

### 安装步骤

- **装 CLI**：用可达地址拉真实脚本、sed 替换内嵌 IP 再执行（短链转发目标也是 2.13，直接跑会超时）：
  ```bash
  curl -fsSL --max-time 30 http://<可达IP>:5000/agent_platform/a2a/computer/install.sh \
    | sed 's/192\.168\.2\.13/<可达IP>/g' | sh
  ```
- **PEP 668 兼容**：Ubuntu 24.04 / Python 3.12 的系统 pip 拒绝 `--user` 安装（
  `externally-managed-environment`）。install.sh 的 pip 兜底分支需要
  `--break-system-packages` 标志；如果脚本版本较旧未包含，手动加：
  ```bash
  sed -i 's|pip install --user|pip install --user --break-system-packages|g' /tmp/install.sh
  ```
  首选 `uv tool install`（自动创建隔离环境，不受 PEP 668 限制）。
- **代理绕过**：如果 `http_proxy` 指向本地代理（Clash/mihomo），内网地址会被代理转发
  导致 502。必须把内网 IP 加入 `no_proxy`：
  ```bash
  export no_proxy="127.0.0.1,localhost,10.77.77.4,192.168.2.13,.local"
  ```
- **setup**：`PYAUTO_PLATFORM_URL=http://<可达IP>:5000 pyauto-computer setup`。setup 会把
  platform_url 持久化进 `~/.pyauto/computer.json`。
- **owner 覆盖**：`setup` 用 `getpass.getuser()` 获取 owner，该函数读取 `LOGNAME`/
  `USER` 环境变量。可用 `LOGNAME=<用户名> pyauto-computer setup` 指定 owner。
- **坑：env 覆盖不能只在 setup 时给**。`agent create/start/...` 子命令只读
  `consts.platform_url()`（= `PYAUTO_PLATFORM_URL` 或内置默认），**不读 computer.json 里
  持久化的 platform_url**——setup 成功后直接 `agent create` 仍报「平台不可达」。跨网段机器
  必须把 `export PYAUTO_PLATFORM_URL=...` 写进 shell profile（如 `~/.profile`）长期生效。
- **公共 PyPI 也不可达时**（国内服务器/QNAP 常态，与 troubleshooting 的 Clash 方案并列的
  另一条路）：给 uv 传国内镜像 `UV_DEFAULT_INDEX=https://mirrors.aliyun.com/pypi/simple/`
  再跑 install。注意 install.sh 的 pip 兜底分支在 uv 管理的 Python 上会撞 PEP 668
  `externally-managed-environment` 直接失败——uv 主路径必须一次成功，镜像要在执行脚本前就
  export 好。
- 已知跨网段地址：auto-server 在 10.77.77.0/24 网段是 **10.77.77.4**（QNAP NAS 走此地址
  访问平台，:5000 平台 / :80 nginx 短链同源可用）。

## 僵尸 host：本机活着但平台 offline

`public_url` 启动时固化（见上）。若 host 启动时探测到的 IP 后来平台够不到（如 wg0
未起时探测到 LAN 网卡 qvs0 192.168.50.2，平台改走 10.77.77.x VPN），平台回抓 card
超时 → `register rejected: agent unreachable` 指数退避循环：agent 拿不到 token 永不
再心跳，平台显示 offline；但本机端口照听、agent-card 经 127.0.0.1 可查——「僵尸」。
0.4.4 循环拉起的重复 host 与老 host 写同一个 host.log，日志里新旧进程输出交织。

**权威健康判据**（本机端口监听/curl card 都不算数，会把僵尸误判为健康）——host.log
里同时满足：

1. 平台 IP 回抓 `GET /.well-known/agent-card.json → 200`；
2. `registered: agent_id=N`；
3. 此后不再出现 `register rejected`。

**恢复**（QNAP 实测 2026-11）：crontab 每分钟幂等拉起 supervisor，因此只需杀进程——
先杀 supervisor（防立刻重拉撞端口）再杀 host，等下一分钟 cron 干净拉起。验证三件套：
`host.pid` 存在且与 host 进程 PID 一致、card 通告的 URL 是平台可达 IP、log 出现
`registered: agent_id=`。QNAP 注意：`/etc/config/crontab` 条目以 admin 运行，普通用户
（slb1988）kill 这些进程会 `Operation not permitted`，需 admin 身份。

## 状态文件位置

| 路径 | 内容 |
|---|---|
| `~/.pyauto/computer.json` | 机器凭证（computer_id/token/指纹），`PYAUTO_HOME` 可覆盖根目录 |
| `~/.pyauto/agents.json` | 本机 name → {path, runtime, port, autostart} 映射 |
| `~/.pyauto/logs/supervisor.log` | supervisor 日志 |
| `<workroot>/.pyauto/agent.json` | agent manifest（name/runtime/port/platform_url） |
| `<workroot>/.pyauto/logs/host.log` | agent 运行日志（rotating 5MB×3） |

**注意**：`<workroot>/.pyauto/` 是本机运行状态（pid/token 关联），不要入版本库——仓库的
忽略规则里加 `.pyauto/*`（本仓库 .p4ignore 已加）。

## 手测冒烟（A2A v1.0 wire 细节）

role 枚举写 `ROLE_USER`（不是 `user`），part 直接 `{"text": "..."}`（**没有 kind 字段**）：

```bash
curl -X POST http://<本机IP>:<port>/ -H "A2A-Version: 1.0" -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":"1","method":"SendMessage","params":{"message":{"role":"ROLE_USER","parts":[{"text":"只回复 ok"}],"messageId":"m1"}}}'
```

返回 `TASK_STATE_COMPLETED` + artifacts 里有文本即全链路通（A2A → host → runtime CLI → 回传）。

## 在库实例

| 机器 | computer | agent | 端口 | workroot | 备注 |
|---|---|---|---|---|---|
| WinBuilder3 | #4 | winbuilder3-maindev（agent_id=32） | 9100 | MainDev 仓库根 | 装机细节见 `.team/win-builder/project_pyauto_computer_maindev_agent.md` |
| QNAP NAS453Dmini | #5 | nas | 9100 | `/share/CACHEDEV1_DATA/homes/slb1988` | 跨网段（经 10.77.77.4 访问平台），`PYAUTO_PLATFORM_URL` 已写入 `~/.profile`；runtime=pi，平台未配 relay 走本机总线；无 systemd，supervisor 由 crontab 每分钟拉起（条目在 `/etc/config/crontab`，尾部 `# pyauto-computer` 注释，见上「自启模型」） |
| Sun（admin 工作机） | #2 | sunlaibing（agent_id=30，runtime=pi） | 9100 | `C:\Users\admin` | autostart=on |
| Sun（admin 工作机） | #2 | sun_maindev（runtime=pi） | 9101 | `D:\MainDev` | autostart=on；本机开机自启 = Startup 文件夹 `pyauto-supervisor.vbs`（域策略拒 schtasks，见上「自启模型」） |
| VM-0-3-ubuntu (腾讯云 VPS) | #6 | vps-agent | 9100 | `/home/ubuntu` | 跨网段（经 10.77.77.4 访问平台），wg0 网卡；ufw 需显式 `allow 9100/tcp`；runtime=pi |
| Sun MacBook Pro（macOS 15.6.1） | #9 | mac（runtime=pi） | 9100 | `/Users/sun` | 跨网段（WG 10.77.77.5，经 10.77.77.4 访问平台），`PYAUTO_PLATFORM_URL`/`no_proxy` 已写入 `~/.zshrc`；autostart=on；LaunchAgent 需注入 PATH+PI_BIN（见上「自启模型」） |

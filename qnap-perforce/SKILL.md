---
name: qnap-perforce
description: QNAP NAS 上的 Perforce (Helix Core) 服务器运维。当用户提到 QNAP Perforce、p4d、helix-p4d、P4 服务器、Perforce 迁移、checkpoint、P4 备份、NAS version control、P4 depot 维护、p4d 原生部署、Docker Perforce 故障时触发。即使用户只是抱怨 "P4 连不上了" 或 "perforce server down"，也应触发。
---

# QNAP Perforce 运维

## 环境概览

| 项目 | 值 |
|---|---|
| **NAS 型号** | QNAP NAS453Dmini |
| **CPU** | Intel Celeron J4125 (4核, x86_64) |
| **内存** | 8GB DDR4 |
| **主机名** | NAS453Dmini |

### 当前环境（原生 p4d）

迁移至原生方案，不再依赖 Docker。

| 项目 | 值 |
|---|---|
| **p4d 版本** | P4D/LINUX26X86_64/2024.1/2596294 (2024/05/09) |
| **P4ROOT** | `/share/Container/p4server` |
| **P4PORT** | `1666` |
| **ServerID** | `NAS453Dmini` |
| **二进制路径** | `/usr/local/bin/p4` `/usr/local/bin/p4d` `/usr/local/bin/p4broker` `/usr/local/bin/p4p` |
| **二进制源** | `/share/Container/r24.1.bin.linuxx64.helix-core-server/`（安装包目录，系统更新可能清掉 `/usr/local/bin/` 下的副本，从此目录恢复） |
| **License** | slb1988, 69 users (至 2029/11/15)。启动报 "exceeded the usage limits" 的隔离排查法 → `references/p4-diagnostics-ops.md`「License 启动拒绝」 |
| **启动方式** | 开机自启: watchdog cron (`/etc/config/crontab`) + `@reboot` 双保险 |

**当前配置 (`p4 configure show allservers`)**:
```
P4PORT = 1666
dm.user.noautocreate = 2
monitor = 1
unicode = 1
journalPrefix = /share/Container/p4server/checkpoints/NAS453Dmini
```

**Server 类型**: `commit-server`

### 旧环境（Docker，待下线）

Docker 版 Perforce 容器 `helix-p4d-1`，数据在 `/share/Container/perforce`。详见：
- 容器配置 & OOM 排障 → `references/docker-p4d.md`
- 完整数据库清单、历史事件 → `references/p4d-server.md`
- 通用诊断/护栏运维 → `references/p4-diagnostics-ops.md`
- Docker → 原生迁移实录 → `references/native-migration.md`

## 本地连接

```bash
export P4PORT=1666
p4 info
```

## 副本工具

| 工具 | 路径 | 用途 |
|---|---|---|
| `p4` | `/usr/local/bin/p4` | CLI 客户端 |
| `p4d` | `/usr/local/bin/p4d` | 服务端守护进程 |
| `p4broker` | `/usr/local/bin/p4broker` | Broker 代理（未部署） |
| `p4p` | `/usr/local/bin/p4p` | Proxy 代理（未部署） |
| Keygen | `/share/Container/r24.1.bin.linuxx64.helix-core-server/Keygen` | License 生成 |
| `p4-verify.sh` | `/share/homes/slb1988/scripts/p4-verify.sh` | 全 depot `verify -q` 体检 + 迁移验收（`--compare-src <旧目录>` 对比 archive 清单）。日志 `$P4ROOT/logs/verify-*.log`，`RESULT: FAIL`/exit≠0 即不过。**任何迁移/恢复必须 PASS 才算完成** |

## 启停

### QNAP 双 cron 架构（关键）

QNAP 运行两个 cron 守护进程，行为不同：

| cron 守护进程 | 读取的 crontab | 支持 `@reboot` |
|---|---|---|
| `busybox crond` | `/etc/config/crontab` | ❌ **不支持** — `@reboot` 行被静默忽略 |
| `/usr/sbin/crond` (Vixie) | `/tmp/cron/crontabs/admin` | ✅ 支持 |

`/etc/config/crontab` → `/tmp/cron/crontabs/admin` 的同步**仅在系统启动时**发生，`config_cache_util` 不会触发此同步。因此直接编辑 `/etc/config/crontab` 添加 `@reboot` **不可靠**。

### 自启方案：Watchdog + @reboot 双保险

**Watchdog 脚本** `/share/homes/slb1988/scripts/p4d-start.sh`（idempotent — 已运行时立即退出）：
```bash
#!/bin/sh
P4D=/share/Container/r24.1.bin.linuxx64.helix-core-server/p4d
P4ROOT=/share/Container/p4server
pidof p4d > /dev/null 2>&1 && exit 0
sleep 30
$P4D -r $P4ROOT -p 1666 -L $P4ROOT/logs/log -J $P4ROOT/logs/journal -d
```

在 `/etc/config/crontab` 中同时有：
```
@reboot sleep 30 && /share/.../p4d -r /share/Container/p4server -p 1666 ... -d
* * * * * /share/homes/slb1988/scripts/p4d-start.sh
```

- `@reboot` — 如果 Vixie crond 识别，开机即启动（最优路径）
- `* * * * *` watchdog — 如果 `@reboot` 失效，最多 1 分钟后自动拉起

### 手动启停

```bash
# 启动（使用源路径，系统更新后 /usr/local/bin/p4d 可能丢失）
/share/Container/r24.1.bin.linuxx64.helix-core-server/p4d \
  -r /share/Container/p4server -p 1666 \
  -L /share/Container/p4server/logs/log \
  -J /share/Container/p4server/logs/journal -d

# 停止
p4 -p 1666 admin stop
# 或直接 kill
kill $(pidof p4d)
```

## 日志与 Journal

| 路径 | 用途 |
|---|---|
| `/share/Container/p4server/logs/log` | p4d 运行日志 (`-L`) |
| `/share/Container/p4server/logs/journal` | p4d journal (`-J`) |
| `/share/Container/p4server/checkpoints/NAS453Dmini` | checkpoint 前缀 (`journalPrefix`) |

## Checkpoint / 备份

```bash
# 手动 checkpoint
p4d -r /share/Container/p4server -jc

# 恢复 checkpoint
p4d -r /share/Container/p4server -jr <checkpoint_file>
p4d -r /share/Container/p4server -xu  # 升级数据库（如跨版本恢复）
```

## 迁移状态

✅ **已完成**（2026-07-05）。详细过程见 `references/native-migration.md`。

361,465 files / 7 depots，数据与 Docker 版一致。

⚠️ 2026-12-14 发现迁移漏拷全部隐藏路径（`.env`/`.vscode`/`.claude` 等）共 405 个 archive，已从旧 Docker 数据恢复并全量 verify 通过。教训与验收脚本用法见 `references/native-migration.md`「迁移后遗症」——**今后迁移/恢复一律以 `p4-verify.sh --compare-src` PASS 为完成标准**。

---
name: sub2api-server
description: 本机（VM-0-3-ubuntu / 81.68.211.31）Sub2API（LuckeyAPI）部署与运维参考。文档覆盖 Docker Compose 栈、端口映射、命名卷、配置位置，以及前置 nginx 反向代理（luckeyhome.site）。当用户提到启动/停止/重启 sub2api、luckeyhome.site 打不开、改本机 nginx 反代、查看 sub2api 容器时触发。
---

# Sub2API Server (LuckeyAPI)

本机 `VM-0-3-ubuntu`（公网 `81.68.211.31`）运行 Sub2API——AI API 网关，前端品牌 "LuckeyAPI"。
公网经 nginx 反代到 `luckeyhome.site`。

## 架构

```
公网用户
   │  HTTPS https://luckeyhome.site:443
   ▼
nginx (systemd, 监听 0.0.0.0:80/443)
   │  80 → 301 跳转 HTTPS;  443 → proxy_pass http://127.0.0.1:8700
   │  /memory-hub/ → proxy_pass http://10.77.77.6:9288/ (WG 内网, Vue SPA 子路径)
   │  泛解析子域名（dawarich/kids/...）各有独立 sites-available 文件 → WG 内网后端，见下文「子域名反代」
   ▼
sub2api 容器  (宿主机 8700 → 容器内 8080)
   ├── sub2api-postgres  (postgres:18-alpine, 5432, 仅内网)
   └── sub2api-redis     (redis:8-alpine,    6379, 仅内网)
```

## 快速信息

| 项目 | 值 |
|------|-----|
| 主机 | `VM-0-3-ubuntu` / 公网 `81.68.211.31` |
| 部署目录 | `/home/ubuntu/sub2api-build/deploy` |
| Compose 文件 | `docker-compose.yml`（命名卷版本） |
| Compose 项目名 | `deploy`（= 目录名；卷名前缀 `deploy_`） |
| 应用镜像 | `weishaw/sub2api:latest`（本地 tag `sub2api:latest` 同一 ID） |
| 端口 | 宿主机 `8700` → 容器 `8080` |
| 域名 | `luckeyhome.site` / `www.luckeyhome.site` |
| 环境变量 | `/home/ubuntu/sub2api-build/deploy/.env` |
| 数据卷 | `deploy_sub2api_data`、`deploy_postgres_data`、`deploy_redis_data` |
| 网络 | `deploy_sub2api-network`（bridge） |

## 启停命令

```bash
cd /home/ubuntu/sub2api-build/deploy
docker compose up -d                 # 启动整栈（postgres、redis、sub2api）
docker compose ps                    # 状态（应全部 Up (healthy)）
docker compose logs -f sub2api       # 应用日志
docker compose restart sub2api       # 仅重启应用
docker compose down                  # 停止整栈
```

nginx 是 systemd 服务（已 enable，随开机自启）：

```bash
systemctl status nginx
sudo systemctl reload nginx          # 改配置后平滑重载
```

## nginx 反向代理要点

`/etc/nginx/sites-available/default`：

- **80** → `return 301 https://$host$request_uri`（HTTP 强制跳 HTTPS）
- **443** ssl：letsencrypt 证书 `/etc/letsencrypt/live/luckeyhome.site/`
- `proxy_pass http://127.0.0.1:8700`（指向 sub2api 宿主机映射端口）
- 反代带 WebSocket 升级头（`Upgrade` / `Connection: upgrade`），`proxy_buffering off`（适合流式/SSE）
- ACME 校验放行 `/.well-known/acme-challenge/`
- 子路径挂载 Vue SPA（`/memory-hub/` → `http://10.77.77.6:9288/`，含 sub_filter 配方与验证命令）：[vue-spa-subpath-proxy](references/vue-spa-subpath-proxy.md)

## 子域名反代（luckeyhome.site 泛解析）

**DNS 是泛解析**：`*.<sub>.luckeyhome.site` 新子域名无需加 DNS 记录，直接指向 81.68.211.31。

文件布局：根域名配置在 `sites-available/default`；每个兄弟子域名独立文件，参考 `/etc/nginx/sites-available/dawarich` 模板（WebSocket 头 + 1GB body + 300s 超时）。

| 子域名 | 后端（WireGuard `10.77.77.6` = 家里 NAS） | 配置文件 |
|---|---|---|
| `dawarich.luckeyhome.site` | `:3000` | `sites-available/dawarich` |
| `kids.luckeyhome.site` | `:8088`（kid-learning-journey） | `sites-available/kids` |
| `/memory-hub/`（根域子路径） | `:9288` | `sites-available/default` |

新增子域名三步：

```bash
sudo cp /etc/nginx/sites-available/dawarich /etc/nginx/sites-available/<name>   # 改 server_name + proxy_pass 端口
sudo ln -sf /etc/nginx/sites-available/<name> /etc/nginx/sites-enabled/<name>
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d <name>.luckeyhome.site --non-interactive --redirect   # 自动签证书 + 加 80→443 跳转
```

**排障两点**：

- **NAS  nginx 按 Host 头路由**：直接 `curl http://10.77.77.6:<port>/` 会命中 NAS 默认 server，可能返回 502 而后端实际正常；判断后端要用带域名的 `curl https://<name>.luckeyhome.site/` 或加 `-H "Host: ..."`。
- **证书「已续期但网站仍提示过期」**：本机续期走 `dns-dnspod` 插件（非 `--nginx` installer），certbot 续期后不会自动 reload nginx，新证书躺在磁盘上、nginx 内存里还是旧证书。修复：`sudo systemctl reload nginx`。已在 `/etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh` 装好 deploy hook（续期成功自动 reload），复发应不再发生；若 hook 丢失需重建。
- **certbot 首次可能报 secondary validation timeout**：LE 从多区域回源 80 端口，偶发超时，直接重跑同一命令即可成功。

## .env 关键项

| 变量 | 本机值 / 说明 |
|------|--------------|
| `BIND_HOST` | `0.0.0.0` |
| `SERVER_PORT` | `8700`（宿主机对外端口） |
| `POSTGRES_PASSWORD` | `sub2api_pg_2024_secure` |
| `ADMIN_EMAIL` | `admin@sub2api.local`（首次启动自动建的管理员） |
| `JWT_SECRET` / `TOTP_ENCRYPTION_KEY` / `ADMIN_PASSWORD` | 留空 → 每次启动自动生成（生产建议固定，否则重启后会话/2FA 可能失效） |

> 详细部署方法（Docker / 二进制 / macOS）见仓库 `deploy/README.md`；管理员后台 API 用法见 `sub2api-admin` skill。

## 更新升级

**核心系统属性：源码与运行镜像解耦。** 运行中的服务用的是官方预构建镜像 `weishaw/sub2api:latest`，本地仓库 `/home/ubuntu/sub2api-build` 只是 GitHub 克隆——**拉取 GitHub 源码并不会升级运行中的服务**。两者独立，需分别处理。

| 维度 | 更新方式 | 说明 |
|---|---|---|
| 运行服务 | `docker compose pull` + `docker compose up -d` | 镜像 `:latest` 变更→compose 自动重建容器；三个命名数据卷 + `config.yaml` 持久化，JWT 会话不丢 |
| 源码仓库 | `git pull --ff-only origin main` | 只同步代码，不影响运行服务；本地有定制改动时需先 stash 保护（见下） |

版本定位：
- 运行镜像版本：`docker image inspect <img> --format '{{.Config.Labels}}'` → `org.opencontainers.image.version`（如 `0.1.179`）
- 源码对应版本：`git describe --tags`（如 `v0.1.179-32-g354825674` = 比 v0.1.179 领先 32 个提交的 main）

**本地定制需保护（廉价 pull 前必做）**：仓库 `main` 有 2 处本地有意未提交定制，上游更新常会改动同名文件：

| 文件 | 定制内容 | 作用 |
|---|---|---|
| `Dockerfile` | 阿里云 Alpine 镜像源 + `HTTP_PROXY` 建参数 | 国内网络本地构建用 |
| `deploy/docker-compose.yml` | `extra_hosts: luckeyhome.site → host-gateway` | 容器自引用宿主机域名 |

安全拉取流程：`git pull --ff-only`（本地 0 领先时）前先 `git stash push -m "..."`，pull 后 `git stash pop` 还原；若 pop 冲突则手工合入保留定制意图。

> 注意：官方镜像最新发布版（如 v0.1.179）可能落后于最新 main；要部署源码中更新的提交，需用本地定制 Dockerfile 自行 `docker build` 并更改 compose 指向。

## 诊断提示

- 本机 shell 全局设置了 `http_proxy`/`https_proxy` → mihomo `127.0.0.1:7892`。本地验证服务时务必加 `--noproxy '*'`，否则 localhost 请求被代理拦截。
  ```bash
  curl -s --noproxy '*' -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8700/health   # 期望 200
  curl -sk --noproxy '*' -o /dev/null -w "%{http_code}\n" https://127.0.0.1/ -H "Host: luckeyhome.site"   # 期望 200
  ```
- 容器健康检查路径是容器内 `http://localhost:8080/health`（`docker compose ps` 显示 healthy 即应用正常）。

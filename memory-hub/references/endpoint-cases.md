# 公网反代、Dashboard 移动端与用户校验

公网反代 `https://luckeyhome.site/memory-hub/`（经 sub2api 那台 VPS 的 nginx 中转）的 Hub API 已打通（2026-09-08 起）：**Agent API base = `https://luckeyhome.site/memory-hub/agent-api`**（nginx 剥前缀转发到 `10.77.77.6:9287/`；健康检查与带凭证 `/v1/projects` 均 200、匿名 401，原前端不受影响）。不能用 `/memory-hub/api`——那是 dashboard 前端既有 BFF 路由，抢占会冲突。访问者**无需 WireGuard**（仅 VPS→NAS 段走隧道）；客户端默认使用该 base，`MEMORY_HUB_URL` 仍可显式覆盖；API Key 与三个身份头不变（`memory_hook.py` 用 `hub_url + path` 拼接，兼容带前缀 base）。历史教训仍成立：「公网面板能打开」不能当作 API 可用的判据（该反代曾长期只通面板静态页、API 全 404）。

Dashboard 抽取审核在手机竖屏上以信息完整性优先：实体、边、摘要、存在性和审核操作必须全部保留并改用纵向卡片，不能隐藏字段或继续压缩桌面多列表格。桌面表格留在 390px 抽屉内会把摘要列压到约 30px，造成中文逐字竖排；这是布局模型不适合窄容器，不是文案换行问题。

Dashboard 创建/修改用户报 422（非 400）= Pydantic 请求模型在域逻辑之前拒绝，先查 role 的 `Literal[...]`。role 定义重复散落在四处，新增 role 必须全部同步改：`src/memory_hub/api/schemas.py`（Hub 数据面）、`backend/dashboard_backend/routers.py` 的 `AdminCreateUserBody/AdminUpdateUserBody`（管理面 `:9288/api/v1/admin/users`）、`application/accounts.py` 域校验（`role not in {...}`）、frontend `api/types.ts`——漏 dashboard_backend 那处就是 422。guest=只读角色：禁写数据面、不能签发 agent token。

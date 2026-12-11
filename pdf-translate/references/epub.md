# EPUB 双语翻译（bilingual_book_maker）

EPUB 不用 pdf2zh，统一走本机 clone 的 [bilingual_book_maker](https://github.com/yihong0618/bilingual_book_maker)（bbm）。
2026-12-08 全本实测通过：1811 段 / 2h23m / 输入 9.36M token 其中 96% 命中网关缓存。

## 仓库与一次性安装

- 仓库：`/Users/sun/Documents/GitHub/bilingual_book_maker`（直接 clone 上游 yihong0618/bilingual_book_maker，非 fork）
- 虚拟环境在仓库内 `.venv/`（已被 .gitignore 忽略），依赖为 hash 钉版：

```bash
cd /Users/sun/Documents/GitHub/bilingual_book_maker
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt   # 大依赖多，可能超 5 分钟，超时就原命令续跑
.venv/bin/python -c "import ebooklib, openai, rich"   # 验证
```

## 每次转换前：先更到最新（用户硬性要求）

```bash
cd /Users/sun/Documents/GitHub/bilingual_book_maker
git fetch origin && git pull --ff-only
```

- 上游认证走 `gh` 的 GitHub 登录态；仓库是直接 clone 不是 fork，`gh repo sync` 不适用
- 正常情况工作树是干净的（唯一本地产物 `.venv/` 被 gitignore），pull 不会有冲突
- 有冲突时（例如本地改动了被跟踪文件）：`git stash` → `git pull --ff-only` → `git stash pop`，逐文件解冲突；实在乱就备份 `.venv` 后重新 clone 再建环境
- pull 后若 `requirements.txt` 有变化，重跑 `.venv/bin/pip install -r requirements.txt`

## 翻译命令（已验证路径）

网关与 pdf2zh 同一个 build-api-proxy（`10.77.77.4:8600`），但 bbm 走它的 **anthropic 形状**（`/v1/messages`），模型 `k3.1-pro`（与 pi 同款）。
key 的权威来源是 pi 的配置，命令里现场提取，**不要硬编码、不要写进任何文件**：

```bash
cd /Users/sun/Documents/GitHub/bilingual_book_maker
BBM_KEY=$(python3 -c "import json,os;print(json.load(open(os.path.expanduser('~/.pi/agent/models.json')))['providers']['anthropic']['apiKey'])")

# 先小样本验证（前 10 段）
.venv/bin/python make_book.py --book_name "<输入.epub>" \
  --api_format anthropic --api_base http://10.77.77.4:8600 \
  --key "$BBM_KEY" --model k3.1-pro \
  --language "Simplified Chinese" --use_context session --test

# 全本（段数多，放后台）
nohup .venv/bin/python make_book.py --book_name "<输入.epub>" \
  --api_format anthropic --api_base http://10.77.77.4:8600 \
  --key "$BBM_KEY" --model k3.1-pro \
  --language "Simplified Chinese" --use_context session > /tmp/bbm.log 2>&1 &
```

- 输出：输入文件同目录 `<书名>_bilingual.epub`，逐段「英文原段 + 中文译段」对照
- 中途挂掉：原命令加 `--resume` 续传
- `--use_context session` 保持全书术语一致，且让网关 prompt 缓存命中（实测 96%），不要省
- 进度查看：`tail -c 500 /tmp/bbm.log`（tqdm 进度条 + token 统计）

## 关键事实与排障

| 事项 | 说明 |
|---|---|
| ~~`DEEPSEEK_API_KEY`~~ | 环境变量里这把 key 已失效（401，2026-12-08 实测），不要再试 |
| 401 authentication_error | 网关虚拟 key 轮换了；重新从 pi 的 `models.json` 提取，或与 vault 根 `.env` 的 `OPENAILIKED_API_KEY` 核对（同一把，用 env-guard helper 读取） |
| 连接超时/代理报错 | 网关在内网；确认 shell `no_proxy` 含 `10.77.77.4`（pdf2zh 侧已确认含，bbm 继承同一 shell 环境即可） |
| 模型名 | anthropic 形状下传 `k3.1-pro`（上游回包显示 `kimi-k3`，正常）；OpenAI 形状的模型名未在 bbm 验证过 |
| 全本秒完、0 段、输出无中文 | epub 是 calibre 从 PDF 转换的，正文全在 `<div>/<span>` 里、没有 `<p>`，默认 `--translate-tags p` 匹配不到段落。确认法：`unzip -p 书.epub '*.xhtml' \| head` 看不到 `<p>`。解法：原命令加 `--plan-classify all`（整书直接分区翻译，无需分类器，anthropic 路由兼容）重跑。2026-12-11 实测：《Unreal Engine Pro》0 段 → 加参后 4715 段正常翻完（生成 23/24 页中文对照） |
| codex 路线 | bbm 支持 `--api_format codex` 花 Codex 订阅额度（本机 codex CLI 已登录），未实测，仅作网关不可用时的备选 |
| 速度基线 | k3.1-pro 推理模型 ~3.6s/段；千段级书籍 ≈ 2 小时量级，务必后台跑 |

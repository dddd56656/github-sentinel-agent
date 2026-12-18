# 部署与配置步骤（SETUP_STEPS）

本仓库为**纯 Python 标准库**实现，无需安装任何第三方依赖。以下按本地体验、LLM 接入、SMTP 邮件发送、GitHub Actions 定时运行、Docker 部署五部分说明。

## 1. 本地零依赖快速启动

```bash
# Python >= 3.10 即可
python --version

# 1) 运行 3 步离线增量去重演示（生成 Markdown / JSON / .eml）
python -m sentinel.cli demo --output-dir output/demo

# 2) 查看 SQLite 增量运行记录
python -m sentinel.cli history --db output/demo/demo_sentinel.db

# 3) 运行完整单元测试（unittest 原生通过，同时兼容 pytest）
python -m unittest discover -s tests -p "test_*.py" -v
```

> 安全说明：`demo` 和 `--dry-run-mail` **绝不会**发出真实网络请求或邮件，仅在本地生成 RFC-5322 `.eml` 预览文件，可直接用 Thunderbird / Outlook / 文本编辑器打开核查排版与附件。

## 2. 配置订阅源与环境变量

```bash
cp .env.example .env
cp config/subscriptions.example.json config/subscriptions.local.json
```

在 `config/subscriptions.local.json` 中编辑你关注的仓库（`github.repos`）与 Hacker News 过滤词（`hacker_news.keywords`、`min_score`）。`.env` 与 `config/subscriptions.local.json` 均已加入 `.gitignore`，不会误提交。

### 提高 GitHub API 配额

匿名调用 GitHub REST API 限额为 **60 次/小时**。在 `.env` 中填入最小权限 Personal Access Token（仅需公开仓库只读权限，私有仓库再勾选 `repo`）可提升至 **5,000 次/小时**：

```dotenv
GITHUB_TOKEN=ghp_xxxxxxxxxxxxxxxxxxxx
```

在线抓取并仅生成 `.eml` 预览（不发真实邮件）：

```bash
python -m sentinel.cli run \
  --config config/subscriptions.local.json \
  --live \
  --dry-run-mail
```

## 3. 接入 LLM 摘要后端（可选）

`SENTINEL_LLM_PROVIDER=auto` 时的优先级为：

1. `DEEPSEEK_API_KEY` → DeepSeek（默认 `https://api.deepseek.com/v1`，模型 `deepseek-chat`）
2. `OPENAI_API_KEY` → 任意 OpenAI 兼容接口（OpenAI / 通义千问 DashScope / 硅基流动 / vLLM / OneAPI）
3. `OLLAMA_BASE_URL` → 本地 Ollama（如 `http://127.0.0.1:11434`，模型 `qwen2.5:7b`，无需 Key）
4. 以上均未配置 → **规则抽取摘要（本地确定性兜底）**，研报顶部会明确标注 `摘要引擎：规则抽取摘要（未配置 LLM API Key，本地确定性兜底）`。

若远端 API 超时或返回异常，也会自动降级为规则摘要，并在报告头部写明降级原因，确保每日任务不中断。

## 4. 配置真实 TLS SMTP 发信

仅在显式传入 `--send-mail`（且不传 `--dry-run-mail`）时才会触发真实 SMTP 连接；且当增量 diff 为 **0 新增 / 0 变更**时默认跳过发信，避免骚扰收件人。

常见邮箱示例：

| 服务商 | `SMTP_HOST` | `SMTP_PORT` | `SMTP_USE_SSL` | `SMTP_USE_STARTTLS` | 密码说明 |
| :--- | :--- | :---: | :---: | :---: | :--- |
| QQ 邮箱 | `smtp.qq.com` | `465` | `true` | `false` | 使用授权码，非登录密码 |
| 163 邮箱 | `smtp.163.com` | `465` | `true` | `false` | 开启 SMTP 服务后的客户端授权密码 |
| Gmail | `smtp.gmail.com` | `587` | `false` | `true` | 开启两步验证后的 App Password |

先干跑检查 `.eml`，确认无误后再执行真实发送：

```bash
python -m sentinel.cli run --config config/subscriptions.local.json --live --dry-run-mail
python -m sentinel.cli run --config config/subscriptions.local.json --live --send-mail
```

## 5. GitHub Actions 定时托管（零服务器成本）

仓库已内置 [daily_report.yml](../.github/workflows/daily_report.yml)：

- 定时策略：每日 `01:00 UTC`（北京时间 `09:00`）自动运行。
- 手动触发：在 GitHub 仓库 **Actions → Daily Open-Source Intelligence Brief → Run workflow** 中可选择 `offline/live`、`dry-run/send`、`zh/en`。
- 状态持久化：使用 `actions/cache/restore` 与 `actions/cache/save` 跨运行保存 `data/sentinel_state.db`，实现增量去重。
  > 提示：GitHub Actions cache 7 天未访问会被清理，若需要永久审计历史，可将 SQLite 文件改为提交到独立分支或上传到对象存储。
- 推荐在 **Settings → Secrets and variables → Actions** 配置：
  - 可选：`SENTINEL_GITHUB_TOKEN`（默认会回退使用内置 `github.token`）
  - 可选：`DEEPSEEK_API_KEY` 或 `OPENAI_API_KEY`、`OPENAI_BASE_URL`、`OPENAI_MODEL`
  - 可选：`SMTP_HOST`、`SMTP_PORT`、`SMTP_USE_SSL`、`SMTP_USE_STARTTLS`、`SMTP_USERNAME`、`SMTP_PASSWORD`、`SMTP_FROM`、`SMTP_TO`

## 6. Docker 运行

```bash
docker build -f deploy/Dockerfile -t github-sentinel-agent:local .

# 离线演示
docker run --rm -v "$PWD/output:/app/output" github-sentinel-agent:local

# 每日 UTC 01:00 定时在线巡检（干跑邮件）
docker run --rm \
  --env-file .env \
  -v "$PWD/data:/app/data" \
  -v "$PWD/output:/app/output" \
  github-sentinel-agent:local \
  run --live --dry-run-mail --schedule daily_utc --daily-utc 01:00
```

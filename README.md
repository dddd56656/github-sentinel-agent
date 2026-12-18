# github-sentinel-agent

> **纯 Python 标准库**实现的自动化开源研报机器人：抓取 GitHub 仓库动态与 Hacker News 热点 → SQLite 增量去重与变更追踪 → 可插拔 LLM 摘要（含本地确定性兜底）→ 生成中/英文 Markdown + JSON 研报 → 安全 `.eml` 干跑预览或 TLS SMTP 投递。

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Dependencies](https://img.shields.io/badge/dependencies-stdlib%20only-2ea44f)
![License](https://img.shields.io/badge/License-MIT-blue.svg)

## 核心特性

- **零强制第三方依赖**：`sentinel/` 全部基于 Python 标准库（`urllib`、`sqlite3`、`email`、`smtplib`、`argparse`、`json`、`hashlib`），任意 Python 3.10+ 环境克隆即跑。
- **双源采集 + 离线回放**：支持 GitHub REST API（仓库快照、Issues、PRs、Releases）、Hacker News Firebase API，以及内置确定性离线快照 [fixtures/](fixtures/)（含波次 2 变更快照 `fixtures/updates_wave2/`）。
- **SQLite 增量去重（杜绝重复推送）**：[diff_store.py](sentinel/diff_store.py) 基于 SHA-256 指纹追踪已见 Issue / PR / Release / HN ID；完全相同回放产出 **0 重复**，状态或评论变更精准识别（如 PR `open → closed`、`comments 7 → 12`），且忽略 HN 分数抖动带来的误报。
- **可插拔摘要引擎（明确标注来源）**：支持 DeepSeek / OpenAI 兼容 HTTP 接口 / 本地 Ollama，未配置 API Key 或远端异常时自动降级为**规则抽取摘要（本地确定性兜底）**，并在研报头部显式标注，不伪造 LLM 输出。
- **中/英文研报模板 + JSON 导出**：固定输出 `核心更新` / `PR 与 Issue 趋势` / `HN 热点` / `待跟进建议`（英文版为 `Key Updates` / `PR & Issue Trends` / `Hacker News Highlights` / `Actionable Follow-ups`）。
- **安全邮件策略**：默认 `--dry-run-mail` 仅写入 RFC-5322 `.eml` 预览文件（含纯文本 + HTML + Markdown 附件）；仅在显式传入 `--send-mail` 且配置完整凭据时才会发起 TLS SMTP（`SMTP_SSL` / `STARTTLS`）真实发信，0 变更轮次默认跳过。
- **定时托管与自动化**：内置轻量 `once` / `interval` / `daily_utc` 调度器，附带 GitHub Actions 定时工作流 [daily_report.yml](.github/workflows/daily_report.yml)、CI 工作流 [ci.yml](.github/workflows/ci.yml) 与 [deploy/Dockerfile](deploy/Dockerfile)。

## 流水线架构

```mermaid
flowchart LR
    GH["GitHub REST API<br/>(Repos / Issues / PRs / Releases)"] --> F["fetchers.py"]
    HN["Hacker News Firebase API"] --> F
    FX["fixtures/ 离线快照"] -.-> F
    F --> D["diff_store.py<br/>(SQLite SHA-256 增量去重)"]
    D --> S["summarizer.py<br/>(DeepSeek / OpenAI / Ollama / 规则兜底)"]
    S --> R["report.py<br/>(Markdown + JSON 研报)"]
    R --> M["mailer.py<br/>(.eml 干跑预览 / TLS SMTP)"]
    SCH["scheduler.py<br/>(once / interval / daily_utc)"] --> F
```

## 目录结构

```text
github-sentinel-agent/
├── .github/workflows/
│   ├── ci.yml                     # Python 3.10-3.12 编译、单测与离线 demo CI
│   └── daily_report.yml           # 每日 01:00 UTC 定时研报 + 手动触发 + SQLite cache
├── config/
│   └── subscriptions.example.json # 订阅仓库、HN 阈值/关键词与调度示例
├── deploy/
│   └── Dockerfile                 # python:3.11-slim 镜像（零 pip 安装）
├── docs/
│   └── SETUP_STEPS.md             # 完整配置、LLM、SMTP、Actions 与 Docker 步骤
├── fixtures/                      # 离线演示基准快照与波次 2 更新快照
│   └── updates_wave2/
├── sentinel/
│   ├── config.py                  # JSON 订阅配置与 .env 加载器
│   ├── models.py                  # 强类型 dataclass 数据契约
│   ├── fetchers.py                # GitHub / HN / Offline 采集器
│   ├── diff_store.py              # SQLite 增量状态库与变更字段检测
│   ├── summarizer.py              # DeepSeek / OpenAI / Ollama / 规则兜底摘要器
│   ├── report.py                  # 中/英文 Markdown + JSON 研报生成
│   ├── mailer.py                  # TLS SMTP 发信与 RFC-5322 .eml 干跑写入
│   ├── scheduler.py               # 单次 / 间隔 / 每日 UTC 调度器
│   └── cli.py                     # CLI 入口（demo / run / history）
├── tests/
│   └── test_sentinel.py           # 14 项 unittest/pytest 兼容测试
├── .env.example
├── LICENSE                        # MIT (2026 苏炜炜)
└── pyproject.toml
```

## 快速开始

```bash
# 1. 运行 3 步离线增量演示（不联网、不发真实邮件）
python -m sentinel.cli demo --output-dir output/demo

# 2. 查看 SQLite 运行历史
python -m sentinel.cli history --db output/demo/demo_sentinel.db

# 3. 运行单元测试（兼容 pytest）
python -m unittest discover -s tests -p "test_*.py" -v
```

### 常用 CLI 命令

```bash
# 在线抓取（推荐配置 GITHUB_TOKEN），仅生成本地 .eml 预览
python -m sentinel.cli run --config config/subscriptions.local.json --live --dry-run-mail

# 输出英文研报且不导出 JSON
python -m sentinel.cli run --offline --lang en --no-json --dry-run-mail

# 按每日 01:00 UTC 定时运行（仅在确认 .eml 无误后改用 --send-mail）
python -m sentinel.cli run --live --dry-run-mail --schedule daily_utc --daily-utc 01:00
```

完整配置（QQ/163/Gmail SMTP、DeepSeek/OpenAI/Ollama、GitHub Actions Secrets、Docker 部署）请见 [docs/SETUP_STEPS.md](docs/SETUP_STEPS.md)。

## 实测验证结果

在 Windows / Python `3.11.5` 环境下实测通过（未配置任何外部 API Key，未联网发信）：

- `python -m compileall -q sentinel tests`：**exit 0**
- `python -m unittest discover -s tests -p "test_*.py" -v`：**Ran 14 tests in 1.881s — OK**
  - 覆盖：配置与 `.env` 解析、离线快照与 HN 过滤、Mock GitHub/HN HTTP 请求、SQLite 三轮增量去重与事务回滚、HN 分数抖动忽略、规则摘要兜底标注、Mock OpenAI/Ollama HTTP 请求体与异常降级、中/英文 Markdown 报告与 JSON 导出、RFC-5322 `.eml` 干跑附件解析、Mock `SMTP_SSL`/`STARTTLS` 流程、调度延迟计算与 CLI 端到端。
- `python -m sentinel.cli demo --output-dir output/demo` 实测摘要：

```text
[Run 1 (baseline snapshot)]
  run=#1 | new=11 | updated=0 | unchanged_skipped=0 | total_seen=11
[Run 2 (identical replay — expect 0 duplicates)]
  run=#2 | new=0 | updated=0 | unchanged_skipped=11 | total_seen=11
[Run 3 (wave2 updates — expect 1 updated PR + 1 new release + 1 new HN)]
  run=#3 | new=2 | updated=1 | unchanged_skipped=10 | total_seen=13
```

> 说明：本仓库 `live` 抓取路径与真实 `SMTP` 发信路径已通过 Mock 单元测试验证协议与请求体；因演示环境无真实邮件/LLM 密钥，未发起真实外网邮件发送。

## 开源协议

MIT License © 2026 苏炜炜，详见 [LICENSE](LICENSE)。

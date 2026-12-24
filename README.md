# 竞品分析 Agent

竞品调研自动化 Web SaaS（匿名、免费）。需求与设计见 `specs/competitor-analysis-agent/`。

当前进度：**M4 硬化**（在 M3 P1 基础上：成本护栏与降级、指标与告警、离线评测集与注入用例、Docker Compose 部署、负载演练脚本、AC-006 竞品 URL 校验）。

> 说明：未配置外部 API Key 时仍可完整跑通流程——不可用来源降级为 `unavailable`/`no_data`、任务终态为 `partial_success`、报告“数据覆盖”如实标注。`DEEPSEEK_API_KEY` / `TAVILY_API_KEY` / `FIRECRAWL_API_KEY` 用于真实识别、搜索、抓取与抽取；`X_BEARER_TOKEN` 可选（为空时 X 来源自动 `unavailable`）。

## 技术栈

- 后端：Python（3.13 开发环境；要求 ≥3.12）+ FastAPI + SQLAlchemy 2.0 async + Alembic + SQLite
- 前端：Next.js 15（App Router）+ TypeScript + Tailwind CSS

## 后端

```bash
cd backend
py -3.13 -m venv .venv
.venv/Scripts/python -m pip install -e ".[dev]"   # Windows；其他平台用 .venv/bin/python
cp .env.example .env                               # 按需修改 IP_HASH_SALT 等

.venv/Scripts/python -m alembic upgrade head       # 建表（需先创建 data/ 目录或使用默认路径）
.venv/Scripts/python -m uvicorn app.main:app --reload --port 8000
```

验证：`curl -i http://localhost:8000/healthz` 应返回 `{"status":"ok"}` 并带 `Set-Cookie: anon_sid=...`。

测试：

```bash
cd backend
.venv/Scripts/python -m pytest
```

## 前端

```bash
cd frontend
pnpm install
pnpm dev          # http://localhost:3000（需后端运行在 8000）
pnpm typecheck
pnpm build
```

环境变量：`NEXT_PUBLIC_API_BASE_URL`（默认 `http://localhost:8000`）。

## 目录

```
backend/
  app/
    main.py                 # create_app 工厂、中间件、路由、inline worker 生命周期
    config.py               # Settings（环境变量）
    db.py                   # async engine / sessionmaker / Base
    errors.py               # AppError、错误码、统一错误包络
    observability.py        # structlog JSON 日志 + 脱敏 + trace_id
    worker.py               # 任务认领（queued→running）与轮询循环
    middleware/anonymous.py # 匿名会话 Cookie（anon_sid）
    middleware/request_context.py
    tools/registry.py       # ToolDef / ToolRegistry / ToolResult
    tools/context.py        # ToolContext / BudgetState
    tools/search_web.py     # Tavily 搜索工具
    tools/fetch_page.py     # Firecrawl 抓取工具（Playwright 兜底预留）
    tools/ssrf_guard.py     # 抓取安全 / SSRF 防护
    tools/cache.py          # source_cache（TTL 72h）
    llm/client.py           # LLMService：structured / tool_loop
    llm/providers/deepseek.py
    llm/schemas.py          # 各步骤结构化输出模型
    llm/prompts/*.md        # 系统提示词（PROMPT_VERSION=v1）
    llm/injection.py        # 不可信内容包裹/清洗
    adapters/               # official / pricing 来源适配器
    pipeline/               # orchestrator + collect/extract/synthesize/persist + pricing 归一化
    models/tables.py        # 10 张表的 ORM 映射
    services/               # products / jobs / tokens / events / ip
    api/                    # health / products / competitors / jobs / reports
  alembic/                  # 迁移脚本
  tests/
frontend/
  app/page.tsx              # 输入 → 识别确认 → 竞品确认
  app/jobs/[token]/page.tsx # 任务进度页（SSE + 轮询兜底、取消）
  app/r/[token]/page.tsx    # 报告页（定价对比 / 数据覆盖 / 来源清单）
  components/report-view.tsx
  lib/api/                  # client / types / errors
specs/                      # 需求与设计文档
```

## M1 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/v1/products/resolve` | 产品识别（`{query}` → 候选 + `needs_disambiguation`） |
| POST | `/api/v1/competitors/discover` | 竞品推荐（3–5 个，含理由） |
| POST | `/api/v1/jobs` | 创建任务（匿名会话 + `Idempotency-Key`，竞品 1–6 个） |
| GET | `/api/v1/jobs/{job_token}` | 状态 / 进度 / 错误 / 完成时返回 `report_access_token` |
| GET | `/api/v1/jobs/{job_token}/events` | SSE 进度（支持 `Last-Event-ID`，心跳 15s） |
| POST | `/api/v1/jobs/{job_token}/cancel` | 取消任务 |
| GET | `/api/v1/reports/{access_token}` | 报告 JSON（schema v1，含全部维度章节） |
| DELETE | `/api/v1/reports/{access_token}` | 删除报告（需 `X-Manage-Token`；之后访问 404） |
| POST | `/api/v1/reports/{access_token}/rerun` | 用原配置重跑生成新任务（需 `X-Manage-Token`；受限流约束） |
| GET | `/api/v1/me/reports` | 本机历史（匿名会话 Cookie） |
| PATCH | `/api/v1/reports/{access_token}` | 链接管理（需 `X-Manage-Token`）：`expires_at` 设置有效期、`regenerate_access_link` 重新生成（旧链立即失效）、`revoke` 撤销 |
| GET | `/api/v1/reports/{access_token}/export` | 导出 `?format=md\|pdf\|json`；JSON 带 `schema_version`，内容含来源 URL 与抓取时间 |
| POST | `/api/v1/reports/{access_token}/language` | 报告语言切换 `{language: zh\|en}`（不重新采集；带管理凭证时持久化，否则仅返回译文） |

产品识别支持中文输入：`POST /api/v1/products/resolve` 检测到查询包含中文且不含 URL 时，先调用模型将产品名转换为英文（附带常见英文别名，如“飞书”→`Feishu`/`Lark`），再带着中英文名称检索官网；响应新增 `translated_query` 字段（未翻译时为 `null`），前端确认页会提示转换结果。翻译失败时自动回退原输入；英文名未识别到结果时用原始输入重试一次。输入为品类名（如“护手霜”）时，返回该品类下 3–5 个常见具体品牌/产品候选，由用户从中选择。

任务 `options` 扩展：`language`、`force_refresh`、`disabled_dimensions`（可取消勾选 positioning/features/reviews/social/swot/opportunities）、`custom_dimensions`（最多 3 个：name/description/fields）、`extra_urls`（最多 10 个：scope_key + url）。

任务创建受限流约束：同一匿名会话并发任务 ≤ 2（`ERR_JOB_LIMIT_REACHED`），同一 IP 每日 ≤ `RATE_LIMIT_DAILY_PER_IP`（默认 3，`ERR_DAILY_LIMIT_REACHED`）。`GET /jobs/{job_token}` 完成后返回 `report_access_token`、`manage_token`（仅创建浏览器保存于 `localStorage["ca:manage:{report_id}"]`）与 `report_id`。

## 成本护栏与降级（§6.8）

- 每次模型调用按配置单价（**Q-5 定稿**：`LLM_PRICE_INPUT_PER_M_USD=0.27`、`LLM_PRICE_OUTPUT_PER_M_USD=1.10`，$/百万 token）估算成本并累加到任务预算；工具调用按 `cost_hint_usd` 计入。
- 预算相对 `MAX_JOB_COST_USD`：
  - **≥ 70%**：进入降级——评论/社交采集平台数减半（样本量减半）；
  - **≥ 90%**：剩余未开始的非核心单元（social、reviews）标记为 `unavailable`（`error_code=cost_budget`），继续完成已开始单元与撰写，缺口体现在 coverage。
- 任务结束写入 `cost_events`（估算总成本）。

## 指标与告警（§13）

- `GET /metrics`（JSON）：任务状态分布、队列深度与最老等待、任务耗时 avg/p50/p95、各来源类型状态分布与成功率、错误码分布、成本统计（总数/均值/最大/上限），以及当前触发的告警列表。
- 告警规则（`services/alerts.py`，每 60s 后台评估 + `/metrics` 实时计算，结构化日志 `alert_triggered`）：来源成功率过低、任务失败率过高、单报告成本超上限、队列积压；阈值由 `ALERT_*` 环境变量配置。

## 质量评测与注入用例（§14）

```bash
cd backend
.venv/Scripts/python -m eval.runner --mode offline   # CI 必跑：20 产品标注集 + 10 条注入用例
.venv/Scripts/python -m eval.runner --mode live      # 需要真实 API Key，发布前人工执行
```

离线模式检查：定价字段与归一化准确率 ≥ 95%、功能状态准确率 ≥ 95%、事实引用覆盖率 = 100%、注入用例全部通过（隔离标签无法逃逸、脚本/零宽/base64 清洗、非白名单 URL 删除）。

**Live 评测基线（2026-12-23，DeepSeek `deepseek-flash`，真实调用）**：20 产品 / 40 次抽取调用（成本约 $0.05）——`pricing_accuracy = 1.0`、`feature_accuracy = 0.9786`（137/140 字段；3 处为模型对功能状态措辞/命名的细微差异）。评测 fixture 已明确表达货币/计价单位（seat/flat/usage/contact sales）与功能状态语义（supported/partial/unsupported，未提及功能不出现在页面以期望 `unknown`）；评分时 `null` 与 `unknown` 等价、未输出的未提及功能计为正确的 `unknown`。

## CI（GitHub Actions）

`.github/workflows/ci.yml` 在 push/PR 时运行三个 job：

| Job | Runner | 内容 |
| --- | --- | --- |
| backend | ubuntu-latest / Python 3.13 | `pytest`（175 条单元/集成/API，不依赖外部 API）+ `python -m eval.runner --mode offline` |
| frontend | ubuntu-latest / Node 22 + pnpm 11 | `pnpm install --frozen-lockfile` → `pnpm typecheck` → `pnpm build` |
| e2e | windows-latest / Python 3.13 + Node 22 | 使用 runner 自带 Microsoft Edge 运行 `pytest e2e`（Mock 后端，无需 API Key） |

本地等价命令：`cd backend && python -m pytest && python -m eval.runner --mode offline`、`cd frontend && pnpm typecheck && pnpm build`、`cd backend && python -m pytest e2e`。

## 端到端测试（Playwright + Microsoft Edge）

```bash
cd backend
.venv/Scripts/python -m pytest e2e -q
```

- 浏览器使用本机 **Microsoft Edge**（`channel="msedge"`，无需下载 Chromium/Playwright 浏览器内核）；如本机无 Edge 需自行安装或改 `e2e/conftest.py` 的 channel。
- 测试自动拉起：`e2e/mock_backend.py`（按 §9 契约返回确定性数据的内存 Mock 后端，不访问任何外部 API）+ 前端 `next dev`（`BACKEND_ORIGIN` 指向 Mock）+ 无头 Edge。
- 覆盖：匿名输入/识别/歧义候选/无法识别、竞品推荐增删（0 个禁用、手动添加校验）、分析选项（维度/自定义维度/补充来源/语言/强制刷新）、任务进度页自动跳转、报告各章节渲染与事实/推断/低置信度徽标、导出入口、中英切换、375px 移动端无溢出与表格滚动、键盘 Tab 焦点可见、本机历史与重跑、删除确认与失效链接 404、报告不存在错误态。
- 说明：`pytest` 默认只跑 `tests/`（单元/集成/API，不依赖浏览器）；E2E 需显式 `pytest e2e`。运行 `next dev` 会覆盖 `.next` 目录，E2E 后如需 `next start` 请重新 `pnpm build`。

## 运行与部署（PostgreSQL 在 192.168.88.140；其余本地；**不使用 Nginx / Docker**）

架构：浏览器 → 前端 Next.js（`:3000`）→ Next `rewrites` 把 `/api/v1/*` 同源转发到本机后端（`127.0.0.1:8000`）→ 后端连接远程 PostgreSQL。浏览器只访问前端端口，Cookie 同源、无需 Nginx 也不需要 CORS。

1. 配置 `backend/.env`：`DATABASE_URL=postgresql+asyncpg://<user>:<password>@192.168.88.140:5432/<database>`（已配置为 `qiye_shujuku`）；密钥与 `MAX_JOB_COST_USD=0.50` 等已写入。
2. 迁移：`cd backend && .venv/Scripts/python -m alembic upgrade head`（自动读取 `backend/.env`）
3. 启动（两种方式任选）：
   - **手动**：双击/运行 `scripts\start-backend.bat` 与 `scripts\start-frontend.bat`；或
     - 后端：`cd backend && .venv/Scripts/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000`
     - 前端：`cd frontend && pnpm build && pnpm exec next start -H 0.0.0.0 -p 3000`
   - **Windows 服务（开机自启 + 崩溃重启）**：装 [NSSM](https://nssm.cc) 后以管理员运行 `scripts\install-windows-services.bat`（安装 `CompetitorAgentAPI` 与 `CompetitorAgentWeb`，日志写到 `backend\logs` / `frontend\logs`）；卸载用 `scripts\uninstall-windows-services.bat`
   - 访问：`http://<本机IP>:3000`（本机 `http://localhost:3000`）
4. 前端代理目标：默认转发到 `http://127.0.0.1:8000`；后端在其他地址/端口时，构建前设置 `BACKEND_ORIGIN`（见 `frontend/.env.example`）。确实需要浏览器直连后端时，才设置 `NEXT_PUBLIC_API_BASE_URL` 并在后端配置 `CORS_ALLOW_ORIGINS`。
5. 独立 worker（可选）：小规模用默认 `WORKER_MODE=inline`（API 进程内执行任务）即可；任务量大时设 `WORKER_MODE=process` 并运行 `scripts\install-worker-service.bat`（或另开终端 `cd backend && .venv/Scripts/python -m app.worker_main`），worker 同时执行留存清理与告警循环
6. 数据备份：`scripts\backup_db.bat`（需 PostgreSQL 客户端 `pg_dump`，支持 `PGPASSWORD`；可用任务计划每天执行，输出到 `backups\`）
7. 运维：留存清理（每日）与告警评估（每 60s）已在 inline worker 或 `worker_main` 进程内定时执行，无需额外 cron；指标见 `http://127.0.0.1:8000/metrics`
8. 安全说明：当前为内网 HTTP，`backend/.env` 设 `COOKIE_SECURE=false`；若对公网开放，需要 TLS（无 Nginx 时可用 uvicorn `--ssl-certfile/--ssl-keyfile` 或前置 Caddy/云负载均衡）并把 `COOKIE_SECURE=true`

说明：`docker-compose.yml` / `backend/Dockerfile` / `frontend/Dockerfile` 作为可选模板保留，当前方案不使用。

## 负载演练

```bash
cd backend
.venv/Scripts/python scripts/load_drill.py --base-url http://127.0.0.1:8000 --concurrency 50 --requests 500
```

## 留存与清理

- 进程内每日清理：过期报告标记删除并清空内容、撤销链接；过期 `source_cache` 与超过保留期的 `source_documents` 删除。
- 手动执行：`cd backend && .venv/Scripts/python -m app.services.retention`

## 已知偏差与说明（相对设计文档）

- Python 3.13（设计写 3.12，本机无 3.12）。
- `report_links.token_plain`：`GET /jobs/{job_token}` 需要向创建浏览器返回 `report_access_token` / `manage_token`，而设计仅存哈希；校验仍以 `token_hash` 为准，后续可改为加密存储或由 job_token 中转。
- 幂等重复提交返回 `201` + `{job_token: null, duplicate: true}`（服务端只存 job_token 哈希，无法二次下发）。
- 评论/社交报告按产品聚合为一条（`platform` 列出参与平台），而非每平台一行；`reviews`/`social` 条目新增 `source_ids` 字段（增量字段，不破坏 schema）。
- 租约恢复：崩溃后过期 `running` 任务会被重新认领，清理未完成的 `source_documents`/`extraction_records` 后从头重跑（报告仅在 persist 阶段一次性写入，不会产生半成品）。
- 每日限流按设计 §8.2 在任务进入 `queued` 时计数，取消/失败不返还。
- `AC-006`：新增 `POST /api/v1/competitors/validate`，手动添加竞品前校验 URL 可达且页面有效（基于 `fetch_page` + SSRF 防护）；“是否软件产品”为启发式（页面内容长度/标题）。
- PDF 导出采用 fpdf2 + 系统 CJK 字体（Q-10 结论：不引入 Playwright/无头浏览器）；字体路径可用 `PDF_CJK_FONT_PATH` 覆盖，找不到字体时降级为仅 ASCII。
- 报告语言切换的翻译结果会写回 `content_json`（带管理凭证时）；评论摘录保持原文不翻译，仅翻译叙事章节、功能名、评论主题名与社交话题；只读访问者只获得译文不落库。
- 自定义维度计数记录在 `extraction_records`（scope_key=all，field_group=custom）；禁用维度时对应来源单元不采集、对应章节为 `null`。
- 手动补充来源作为 `source_type=official`、`platform=manual` 的来源文档参与抽取与引用。
- 外部数据源约束与处理：
  - **Reddit**：本机网络无法直连 reddit.com，Firecrawl 不支持抓取该站，Tavily 不返回 reddit 结果 → 默认多为 `no_data`。已支持 **Reddit 官方 OAuth API**（配置 `REDDIT_CLIENT_ID` / `REDDIT_CLIENT_SECRET`，在 reddit.com/prefs/apps 创建 script 应用，为空时自动回退搜索+抓取）；部署在可访问 Reddit 的网络后即可生效。
  - **X**：需 `X_BEARER_TOKEN`（为空时 X 平台 `unavailable(NO_TOKEN)`）。
  - **SSRF 防护 DNS 兜底**：本机 DNS 被污染/异常（解析到保留地址）时，改用 DNS-over-HTTPS（Cloudflare/Google）复核；仅当 DoH 结果全部为公网地址才放行，否则仍拒绝。
  - **告警降噪**：`source_success_rate_low` 不计入结构性不可用（`no_data` 与 `NO_TOKEN`），避免未配置的平台长期误报；覆盖情况仍完整体现在报告“数据覆盖”与 `/metrics`。
  - **评论页过滤**：`fetch_reviews` 校验来源页确属该产品（G2 `/products/<产品>` 排除分类/对比/AI 页，Capterra `/p/`、Trustpilot `/review/`、Product Hunt `/products/`），优先 `/reviews` 页；slug 须以归一化产品名整体前缀匹配（避免长产品名里的 `ultimate`、`hand` 等通用词误命中其他产品），纯中文名回退用官网域名标识；App Store 的 iTunes 模糊搜索结果须与产品名/官网标识匹配，否则按 `no_data` 处理；Firecrawl 全局并发 2 + 平台并发 2 降低 429。
  - **定价页发现**：官网 URL 带产品路径（如 `/software/confluence`）时优先尝试 `<产品路径>/pricing`，并降权本地化/许可类页面。
- 成本为估算值（未计上下文缓存折扣），模型 token 与估算成本同时写入结构化日志；参数已定稿：**Q-5** 单报告上限 `MAX_JOB_COST_USD=0.50`、LLM 估算单价 0.27/1.10；**Q-9** 单 IP 每日 3 份、暂不接入 CAPTCHA、不设全站每日上限。
- Docker Compose / Dockerfile 已提供，但当前开发机未安装 Docker，未能实际 `docker compose up` 构建验证；Playwright 真实浏览器 E2E 未在本机执行（浏览器内核未安装），前端交互由构建/类型检查与后端 API 测试覆盖。

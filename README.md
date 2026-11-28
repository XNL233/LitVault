# 文枢 · LitVault

[![CI](https://github.com/XNL233/LitVault/actions/workflows/ci.yml/badge.svg)](https://github.com/XNL233/LitVault/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-blue.svg)](https://www.python.org/)

> 本地优先的科研文献知识库与 RAG 智能体：把散落的 PDF 文献，变成可检索、可对话、可溯源、可成稿的知识库。

LitVault 是面向科研人员与小型团队的**私有化文档知识库**。上传 PDF / DOCX / TXT / Markdown 后，系统自动解析目录、按章节分块、生成结构化摘要与文献卡片；提供中英文混合检索、AI 联想、带页码引用的流式问答、多篇文献对比，以及可直接导出的卫健委项目申报书草稿。

[![文枢 LitVault 概览页面：文献统计、入库状态与推荐问题](docs/images/dashboard-4k.png)](docs/images/dashboard-4k.png)

> 截图基于 3840×2160（4K）分辨率采集，点击图片可查看原图。

- **零外部依赖可运行**：没有 API Key 时自动进入演示模式（抽取式摘要 + 哈希向量），上传、检索、问答、导出的完整闭环仍可体验。
- **模型可替换**：DeepSeek / OpenAI 兼容接口 / Ollama，问答模型与向量模型分别配置。
- **本地优先**：SQLite + 本地文件系统 + 进程内向量索引，数据目录可整体迁移；默认只监听 `127.0.0.1`。
- **可溯源**：回答强制 `[n]` 引用，绑定文献、页码与章节；证据不足时拒答，不编造。

> 当前版本仅适用于个人研究、课题组内部知识库与企业内网 MVP，不作为合规认证产品。

---

## 目录

- [功能特性](#功能特性)
- [快速开始](#快速开始)
- [接入模型](#接入模型)
- [使用指南](#使用指南)
- [架构总览](#架构总览)
- [安全与隐私](#安全与隐私)
- [配置项](#配置项)
- [API 概览](#api-概览)
- [项目结构](#项目结构)
- [开发与测试](#开发与测试)
- [数据目录与迁移](#数据目录与迁移)
- [企业化路线](#企业化路线)
- [贡献与许可](#贡献与许可)

---

## 功能特性

| 功能               | 对应技术栈                                                   | 详细说明                                                     |
| ------------------ | ------------------------------------------------------------ | ------------------------------------------------------------ |
| 概览               | Vue 3、FastAPI 统计接口                                      | 汇总文献、入库进度、检索片段和会话。可打开最近文献、按状态筛选、进入推荐问题。前端依赖随项目提供，无需 Node 构建。 |
| 文献管理           | FastAPI、SQLite、SHA-256、本地文件系统                       | 拖拽或批量上传 PDF、DOCX、TXT、Markdown。按内容哈希去重；按题名、摘要和关键词自动归入眼底、图像修复、医学图像等分类，同一篇可跨类。在文献详情可改为自定义分类或恢复自动分类。PDF 在解析时可按中文标题保存。 |
| 后台解析与分块     | Python 线程池、SQLite 任务表、pdfplumber、pypdf、python-docx | 按页提取文本和书签，结合版面规则和模型整理目录，生成带章节和页码的片段。界面可看进度、重试失败任务。没有文本层的扫描件需先做 OCR。 |
| 文献摘要和关键图   | DeepSeek / OpenAI 兼容接口 / Ollama、离线抽取、pdfplumber、PDFium | 提取书目元数据、逐节摘要、文献卡片及追问。按原文编号图注定位关键图，优先展示框架和流程图，点击可返回原页。 |
| 智能检索           | SQLite FTS5 BM25、NumPy 余弦相似度、RRF、哈希或远程 Embedding | 支持关键词、向量和混合检索，先按选中文献及元数据过滤，再融合排序。支持研究分类、离线中英术语检索、在线查询改写和限定范围的文献联想，结果可带着命中片段进入问答。 |
| 知识问答           | RAG、SSE、SQLite 会话、Marked、DOMPurify                     | 按文献范围取证，流式生成可回查页码的引用。可选择证据综述、方法评议、验证方案，支持文献对比。在线回答核对引用编号，离线模式提供原文摘录。 |
| 原文阅读与笔记导出 | PDFium、PNG 磁盘缓存、python-docx                            | 支持高清页图、缩放、按引用定位和原始 PDF 阅读。可导出单篇阅读笔记为 Markdown、DOCX 或 JSON。 |
| 报告书生成         | SQLite 草稿与章节表、FTS5 文献检索、Python 任务队列、LLM、python-docx | 可单独标记申请人前期成果，研究基础章节仅从已标记成果取证。卫健委模板支持选文献起草、逐章编辑和重生成，Word 导出包含封面信息表、编号正文、可编辑表格、页码和集中参考文献。国自然面上模板整理逐章写作提纲和文献依据，正文由申请人撰写。支持 Word 和 Markdown 导出。 |
| 模型与本地库设置   | Vue 3、FastAPI、SQLite、Windows PowerShell                   | 支持网页调整模型、向量和检索参数，并测试连接。切换数据目录前可检查数据库与原件的匹配情况。Windows 启动器支持后台启动和打开默认浏览器。 |
| 权限、审计与备份   | PBKDF2、会话 Cookie、SQLite Backup API、ZIP                  | 可启用管理员和只读角色，登录后普通用户只可读取和管理自己的问答历史，管理员可管理全部会话，系统记录登录及管理操作。完整备份包含 SQLite 快照和已登记的文献原件，也可执行向量重建和数据库维护。 |

---

## 快速开始

### 环境要求

- Windows 10/11、Linux 或 macOS
- Python 3.11+（开发验证版本 3.12.14）
- 首次安装依赖需要访问 PyPI；离线部署见 [docs/deployment.md](docs/deployment.md)

### Windows（推荐）

```powershell
.\start.cmd
```

首次启动会创建 `.venv`、安装依赖、在后台启动服务，并打开 **http://127.0.0.1:8862**。再次双击会复用已运行的服务；`start.cmd -Foreground` 可在终端前台运行，`start.cmd -NoBrowser` 只启动不打开浏览器。

### Linux / macOS

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m app.main
```

或使用 uvicorn：

```bash
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8862
```

### Docker

```bash
docker build -t litvault:2.0.0 .
docker run --rm -p 127.0.0.1:8862:8862 -v litvault-data:/data litvault:2.0.0
```

`deploy/docker-compose.yml` 默认只绑定本机，并预置了数据卷与健康检查。**若要对局域网开放，必须先开启认证并设置管理员密码**，见[安全与隐私](#安全与隐私)。

### 三分钟体验

1. 打开**文献库**，上传 1–2 篇论文，等待状态变为「已入库」。
2. 进入**智能检索**，搜索方法名或研究主题，切换混合 / 关键词 / 向量模式；点击「AI 联想」查看扩展词与相关文献。
3. 进入**知识问答**，询问某篇论文的主要贡献，观察流式回答与 `[1][2]` 引用；点击引用跳转原文页图。
4. 打开**文献详情**，查看目录、结构化摘要、文献卡片与知识片段；可「基于本文提问」或导出 Markdown / DOCX。

---

## 接入模型

未配置模型时系统处于 `demo` 模式（界面显示「演示模式」）；配置任一可用模型后自动切换 `live` 模式。

### 方式一：网页设置（推荐）

**设置 → 模型与检索配置**：

| 配置项 | 示例 |
| --- | --- |
| `llm.provider` | `deepseek` / `openai` / `ollama` |
| `llm.base_url` | `https://api.deepseek.com` |
| `llm.model` | `deepseek-flash` |
| `llm.api_key` | `sk-...`（保存后接口只返回掩码） |
| `llm.thinking` | 结构化抽取建议关闭，降低延迟与费用 |
| `embedding.provider` | `auto` / `openai` / `ollama` / `hash` |

保存后可点「测试大模型」「测试向量」验证连通性。配置写入本地数据库，优先级高于 `.env`。

### 方式二：环境变量

```bash
cp .env.example .env
```

至少填写：

```ini
DEEPSEEK_API_KEY=sk-xxxxxxxx
LLM_MODEL=deepseek-flash
```

### 方式三：Ollama（完全离线）

```bash
ollama pull qwen2.5:7b
ollama pull bge-m3        # 可选：向量模型
```

设置页选择 `ollama`，地址 `http://127.0.0.1:11434`，模型 `qwen2.5:7b`；向量模型填 `bge-m3`。
DeepSeek 官方接口不提供 Embedding，未配置远程向量时使用内置哈希向量，语义召回弱于 BGE-M3 等专用模型。

> **数据外发提示**：使用云端 DeepSeek / 远程 Embedding 时，文献片段与问题会发送到对应接口。涉密或内网合规场景请改用本地 Ollama / vLLM，并在设置页确认 `egress` 提示。

---

## 使用指南

### 上传与入库

- 支持 `.pdf` / `.docx` / `.txt` / `.md`，单文件默认上限 120 MB。
- 上传后进入后台队列（默认 2 并发），界面显示阶段与百分比；相同内容按 SHA-256 去重。
- 扫描版 PDF 没有文本层时会明确失败并提示需要 OCR；可先用企业 OCR 工具转为可检索 PDF。
- 上传时会校验文件头与 DOCX 压缩包结构，伪装扩展名的文件会被拒绝。

### 检索技巧

- 中文索引采用「单字 + 二元组 + 三字组」，专业词、型号、英文缩写都能召回，无需空格分词。
- 混合模式适合大多数场景；关键词模式适合标准号、条款号；向量模式适合“换一种说法”的检索。
- 左侧筛选可叠加合集、标签、年份、类型、收藏；默认过滤归档与失效文档。
- 中文提问英文文献库时，系统会自动翻译检索式并合并中英两路结果。

### 问答与引用

- `[n]` 可点击，依据面板展示原文片段、文献、页码与章节。
- 证据不足时拒答，不编造；临界分数会触发一次「证据充分性审核」。
- 追问单篇文献时，该文献的召回片段上限自动放宽，更容易取到实验指标与超参数。
- 「问答对比」支持最多 4 篇文献的横向比较。
- 回答末尾固定追加免责声明（可在设置中修改）。

### 报告书生成

**报告书生成 → 新建**，选择模板、填写项目名称与已确认的项目材料，勾选参考文献：

- **卫健委申报书**：可逐章生成或按修改要求重生成；导出的 Word 包含封面、基本信息表、页眉页脚、编号标题、首行缩进、Markdown 表格、集中参考文献。
- **国自然面上**：生成逐章写作提纲与文献依据，正文由申请人撰写。
- 项目负责人、单位、申报类别、研究期限等填入封面信息表；未确认的信息保留【待补充】占位，不会编造。
- 草稿保存在文献库中，随完整备份一起迁移。

### 导出与备份

- 文献详情支持 Markdown / DOCX / JSON 导出。
- 设置页可下载完整备份 ZIP（SQLite 快照 + 原件），恢复时解压到新数据目录并切换即可。

---

## 架构总览

```
浏览器（Vue 3 SPA，无需构建）
        │  REST + SSE
FastAPI ─┬─ 文档路由 / 检索 / 问答 / 报告 / 设置 / 管理
         ├─ 解析入库：pdfplumber · pypdf · python-docx → 分块 → 摘要 → 向量
         ├─ 检索：FTS5 BM25 + NumPy 向量 + RRF + 元数据/密级过滤
         ├─ 问答：证据组装 → 提示词护栏 → DeepSeek/OpenAI/Ollama → 引用校验
         └─ 安全：PBKDF2 会话 · RBAC · 密级 · 限流 · 审计 · 备份
存储：SQLite（元数据/分块/会话/任务/审计） · FTS5 · 本地文件 · 内存向量矩阵
```

问答链路：

```
问题 → 会话/范围解析 → 查询改写（可选）→ 中英双语检索
→ RRF 融合 → 密级与元数据过滤 → 置信度判定（不足则拒答）
→ 证据编号 → 护栏提示词 → 流式生成 → 免责声明 → 引用落库
```

更完整的模块职责、数据表与算法细节见 [docs/architecture.md](docs/architecture.md)。

---

## 安全与隐私

LitVault 默认按“本机单用户”设计，安全默认值如下：

- 默认仅监听 `127.0.0.1`；Docker Compose 端口也只绑定本机。
- 默认关闭登录；**一旦对局域网或公网开放，必须设置 `AUTH_ENABLED=true` 并配置 `ADMIN_PASSWORD`**。
- 会话令牌只存 SHA-256 摘要；登录失败限流；不存在用户也执行一次 PBKDF2，避免时序枚举。
- 启用认证后，写操作校验同源（Origin / Sec-Fetch-Site），降低 CSRF 风险。
- 响应统一附加 CSP、X-Frame-Options、X-Content-Type-Options、Referrer-Policy、Permissions-Policy。
- 文献支持 `public/internal/secret` 密级；`viewer` 只能读取 `public/internal`，检索、问答、统计、页图、导出均按密级过滤。
- 本机绝对路径、存储位置、内部向量服务地址与后台任务接口仅管理员可见。
- 上传校验 PDF 文件头、DOCX ZIP 结构、文本编码与压缩炸弹大小。
- 审计日志记录登录、上传、删除、导出、设置变更等操作。

**需要你自行承担的边界**：

- 使用云端模型时，文献片段会离开本机；涉密数据请使用本地模型。
- API Key 以明文保存在本地 SQLite / `.env` 中，请依赖磁盘加密与最小权限。
- 备份 ZIP 包含数据库（含用户、会话、设置），请按敏感文件管理。
- 本项目不是等保/合规认证产品，正式上线前仍需渗透测试与安全评审。

漏洞报告方式与支持版本见 [.github/SECURITY.md](.github/SECURITY.md)；完整威胁模型、已修复问题与残余风险见 [docs/security.md](docs/security.md)。

---

## 配置项

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `LITVAULT_DATA_DIR` | `./data` | 数据目录（数据库、原件、页图缓存、导出、日志） |
| `LITVAULT_HOST` / `LITVAULT_PORT` | `127.0.0.1` / `8862` | 监听地址与端口 |
| `LLM_PROVIDER` | `deepseek` | `deepseek` / `openai` / `ollama` / `mock` |
| `LLM_BASE_URL` | `https://api.deepseek.com` | OpenAI 兼容根地址 |
| `LLM_MODEL` | `deepseek-flash` | 模型名 |
| `DEEPSEEK_API_KEY` / `LLM_API_KEY` | 空 | 模型密钥；为空即演示模式 |
| `EMBEDDING_PROVIDER` | `auto` | `auto` / `openai` / `ollama` / `hash` |
| `EMBEDDING_BASE_URL` / `EMBEDDING_MODEL` | 空 | 远程向量接口与模型 |
| `AUTH_ENABLED` | `false` | 是否启用登录 |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | `admin` / 空 | 初始管理员；密码为空时随机生成并写入 `data/initial_admin.txt` |
| `LITVAULT_TRUST_PROXY` | `false` | 仅部署在反向代理后开启，信任代理追加的最后一个 `X-Forwarded-For` |
| `LITVAULT_COOKIE_SECURE` | `false` | HTTPS 部署时开启，会话 Cookie 加 `Secure` |
| `MAX_UPLOAD_MB` | `120` | 单文件上限 |
| `RETRIEVAL_*` / `CHAT_*` | 见设置页 | 检索与问答参数，网页可调 |

优先级：网页设置（数据库）> 环境变量 > 内置默认值。敏感字段在 API 中一律掩码返回。

---

## API 概览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 健康检查（版本、模式、数据库） |
| GET | `/api/meta` | 应用信息、推荐问题、免责声明、数据外发提示 |
| GET/POST | `/api/documents` · `/upload` | 文献列表 / 多文件上传 |
| GET/PATCH/DELETE | `/api/documents/{id}` | 详情 / 编辑 / 删除 |
| POST | `/api/documents/{id}/retry` · `/reindex` · `/refresh-summary` | 重试解析 / 重建向量 / 重生成摘要 |
| GET | `/api/documents/{id}/file` · `/download` · `/page/{n}` | 原文预览 / 下载 / 页图 |
| GET | `/api/documents/{id}/chunks` · `/export?fmt=md\|docx\|json` | 分块 / 导出 |
| POST | `/api/documents/bulk` | 批量归档、收藏、移动、删除 |
| GET | `/api/search` · `/suggest` | 混合检索 / 输入联想 |
| POST | `/api/search/expand` | AI 查询扩展与相关文献 |
| GET | `/api/filters` | 合集 / 标签 / 年份 / 类型 / 状态计数 |
| POST | `/api/chat` | 问答（SSE：`meta` / `delta` / `done`） |
| GET | `/api/conversations` · `/{id}` | 会话列表 / 详情 |
| GET/PUT | `/api/settings` | 读取 / 保存设置 |
| POST | `/api/settings/test-llm` · `/test-embedding` · `/reindex` | 连通性测试 / 全库重建向量 |
| GET | `/api/stats` | 概览统计 |
| GET | `/api/jobs` · `/{id}` · `/{id}/events` | 任务列表 / 详情 / SSE 进度 |
| GET/POST | `/api/reports` 等 | 报告书模板、草稿、章节生成与导出 |
| GET/POST | `/api/auth/*` · `/api/admin/*` | 登录、用户、审计、备份、系统信息 |

字段与示例见 [docs/api.md](docs/api.md)。

---

## 项目结构

```
KnowledgeBase/
├─ app/                     # FastAPI 后端
│  ├─ main.py               # 应用入口、安全中间件、SPA 回退
│  ├─ config.py             # 路径、默认配置、数据外发提示
│  ├─ db.py                 # SQLite schema、迁移与数据访问
│  ├─ pdf.py                # PDF/DOCX/TXT 解析与页图渲染
│  ├─ text.py               # 分词、标题识别、分块、摘要与引用
│  ├─ llm.py                # DeepSeek/OpenAI/Ollama/Mock 与提示词
│  ├─ embeddings.py         # 远程向量 + 哈希向量 + 内存索引
│  ├─ retrieval.py          # BM25 / 向量 / RRF / 相关文献
│  ├─ ingest.py             # 入库流水线、重建向量、重生成摘要
│  ├─ jobs.py               # 后台任务队列
│  ├─ security.py           # 认证、会话、RBAC、密级、限流
│  ├─ exporting.py          # Markdown / DOCX / 申报书排版
│  ├─ reports.py            # 报告书模板与章节生成
│  ├─ figures.py            # 关键图定位
│  └─ routers/              # documents/search/chat/reports/settings/auth/admin...
├─ web/                     # Vue 3 前端（本地依赖，无需构建）
├─ tests/                   # pytest：解析、检索、SSE、导出、安全回归
├─ scripts/                 # 启动、冒烟、评测、模型验证、目录选择
├─ docs/                    # 架构、API、部署、验收、安全、第三方许可
│  ├─ images/               # 文档与 README 截图
│  └─ README.md             # 文档索引
├─ deploy/                  # docker-compose.yml
├─ .github/                 # CI、Issue/PR 模板、贡献与安全说明
├─ data/                    # 运行时数据（已 gitignore）
├─ start.cmd                # Windows 一键启动
├─ .env.example
├─ Dockerfile
├─ requirements.txt
├─ CHANGELOG.md
├─ LICENSE
└─ README.md
```

完整文档索引见 [docs/README.md](docs/README.md)。

---

## 开发与测试

```bash
python -m venv .venv
.venv/bin/python -m pip install -r requirements.txt

# 单元与 API 测试（使用临时数据目录，不污染 data/）
PYTHONPATH=. .venv/bin/python -m pytest tests -q

# 启动后做端到端冒烟检查
.venv/bin/python scripts/smoke.py

# 验证真实模型链路（需配置 Key）
.venv/bin/python scripts/verify_llm.py

# 检索评测（CSV：问题、标准文献、关键词、是否应拒答）
.venv/bin/python scripts/evaluate.py docs/eval-set.example.csv
```

Windows 下把 `.venv/bin/python` 换成 `.\.venv\Scripts\python.exe`，并设置 `$env:PYTHONPATH="."`。
当前测试覆盖：中文分词与 FTS、标题识别、章节切分、元数据抽取、上传→解析→检索、SSE 问答、设置读写、导出、密级隔离、安全响应头、会话哈希与文件类型校验。

---

## 数据目录与迁移

默认数据目录：

```
data/
├─ litvault.db      # 元数据、分块、会话、任务、设置、审计、报告草稿
├─ files/           # 原始 PDF / DOCX / TXT / MD（必须与数据库一起迁移）
├─ pagecache/       # 页图缓存（可删除，首次访问会重建）
├─ exports/         # 导出文件（可选）
└─ logs/            # 运行日志（可选）
```

**迁移或切换数据目录时**：

1. 停止服务，复制**整个 `data/` 目录**到新位置最稳妥。
2. 若只想搬必要文件：`litvault.db` + `files/` 是必须的；`pagecache/` 可丢弃，`exports/`、`logs/` 可选。
3. 在新环境设置 `LITVAULT_DATA_DIR` 指向新目录，或通过网页「设置 → 本地数据库」选择目录；进程环境变量优先于网页配置。
4. `.litvault-storage.json` 记录网页选择的目录，属于本机配置，**不要提交到仓库**。

备份建议直接使用「设置 → 下载完整备份 ZIP」，它包含数据库快照与全部原件。

---

## 企业化路线

1. **解析增强**：OCR（PaddleOCR / MinerU）、版面分析与表格抽取；可替换为 RAGFlow DeepDoc。
2. **存储替换**：SQLite → PostgreSQL；FTS5 → Elasticsearch/OpenSearch；内存向量 → Milvus/PGVector；对象存储 → MinIO。
3. **模型内网化**：vLLM / SGLang 部署 Qwen、DeepSeek 蒸馏版；BGE-M3 / BCE 向量与重排序，全部走内网网关。
4. **编排升级**：LangGraph 多智能体（检索、纪要、技改 Demo、合规审查），现有 API 作为工具层。
5. **安全合规**：OA SSO/LDAP、文档级 ACL、水印脱敏、审计接入 SIEM、渗透测试与等保 2.0 测评。
6. **运营闭环**：50+ 业务问题评测集、召回率与引用正确率看板、答案抽检与文档巡检。

---

## 贡献与许可

欢迎提交 Issue 与 Pull Request。开发环境、代码风格与提交约定见 [.github/CONTRIBUTING.md](.github/CONTRIBUTING.md)；安全问题请按 [.github/SECURITY.md](.github/SECURITY.md) 私下报告，不要公开提交漏洞细节。

本项目采用 [MIT License](LICENSE)。第三方依赖与前端 vendor 文件的许可见各自项目主页。

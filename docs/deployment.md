# 部署与运维手册

本文覆盖个人电脑、企业内网服务器、离线环境与容器化部署，以及备份、升级和常见故障处理。

## 1. 运行形态

| 形态 | 适用场景 | 入口 |
| --- | --- | --- |
| 本机直跑 | 个人科研、答辩演示 | `python -m app.main` |
| Windows 服务 | 部门内网小规模常驻 | NSSM + 虚拟环境 |
| Linux systemd | 企业服务器 | `uvicorn` + systemd |
| Docker Compose | 标准化交付、离线镜像 | `deploy/docker-compose.yml` |
| 反向代理后 | 需要域名、HTTPS、SSO | Nginx/Caddy → 127.0.0.1:8862 |

默认监听 `127.0.0.1:8862`，数据目录 `./data`。单实例即可支撑个人/小团队；多人生产请先阅读[架构说明的容量基线](architecture.md#10-性能与容量基线)。

## 2. 离线安装（内网/无外网）

在一台可联网、**同操作系统同 Python 版本**的机器上下载 wheels：

```bash
# 建议与目标机一致的 Python 3.12、平台（Windows/Linux）
python -m pip download -r requirements.txt -d wheels --only-binary=:all:
```

将项目目录与 `wheels/` 一起拷入内网，然后：

```bash
python -m venv .venv
.venv/bin/python -m pip install --no-index --find-links=wheels -r requirements.txt
```

Windows：

```powershell
.\.venv\Scripts\python.exe -m pip install --no-index --find-links=wheels -r requirements.txt
```

> 注意：`pdfplumber`、`pypdfium2`、`numpy` 都有平台相关 wheel，务必在与目标机相同的 OS/架构/Python 小版本上下载。若内网有 PyPI 镜像，也可配置 `pip.conf` 直接安装。

## 3. 环境变量

复制 `.env.example` 为 `.env`，至少关注：

```ini
LITVAULT_DATA_DIR=E:\data\litvault     # 或 /data/litvault
LITVAULT_HOST=127.0.0.1
LITVAULT_PORT=8862
AUTH_ENABLED=true
ADMIN_USERNAME=admin
ADMIN_PASSWORD=请改成强口令           # 留空则首启随机生成到 data/initial_admin.txt
MAX_UPLOAD_MB=200
# 模型
DEEPSEEK_API_KEY=sk-xxxx
LLM_MODEL=deepseek-flash
# 或 Ollama
# LLM_PROVIDER=ollama
# LLM_BASE_URL=http://127.0.0.1:11434
# LLM_MODEL=qwen2.5:7b
```

启用认证后，首次启动会创建管理员；若未设置 `ADMIN_PASSWORD`，随机口令写入 `data/initial_admin.txt`（仅首次），登录后请立即修改。

应用日志同时写入 `data/logs/litvault.log`（单文件 5MB、保留 5 个轮转），可直接接入企业日志采集；服务托管日志（NSSM/systemd/compose）作为补充。

## 4. Windows 服务（NSSM）

```powershell
# 下载 nssm 并放入 PATH，然后：
nssm install LitVault "E:\Workspace\Deepseek\knowledge_base\.venv\Scripts\python.exe" "-m app.main"
nssm set LitVault AppDirectory "E:\Workspace\Deepseek\knowledge_base"
nssm set LitVault AppEnvironmentExtra "PYTHONPATH=." "PYTHONIOENCODING=utf-8"
nssm set LitVault AppStdout "E:\data\litvault\service.out.log"
nssm set LitVault AppStderr "E:\data\litvault\service.err.log"
nssm set LitVault Start SERVICE_AUTO_START
nssm start LitVault
```

或用任务计划程序：触发器"计算机启动时"，操作 `powershell -NoProfile -Command "cd E:\...; $env:PYTHONPATH='.'; .\.venv\Scripts\python.exe -m app.main"`。

## 5. Linux systemd

```ini
# /etc/systemd/system/litvault.service
[Unit]
Description=LitVault knowledge base
After=network.target

[Service]
Type=simple
User=litvault
WorkingDirectory=/opt/litvault
Environment=PYTHONPATH=/opt/litvault
Environment=PYTHONIOENCODING=utf-8
EnvironmentFile=/opt/litvault/.env
ExecStart=/opt/litvault/.venv/bin/python -m app.main
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now litvault
sudo journalctl -u litvault -f
```

## 6. Nginx 反向代理与 HTTPS

```nginx
server {
    listen 443 ssl;
    server_name kb.example.internal;
    ssl_certificate     /etc/nginx/certs/kb.crt;
    ssl_certificate_key /etc/nginx/certs/kb.key;
    client_max_body_size 200m;

    location / {
        proxy_pass http://127.0.0.1:8862;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        # SSE 必须关闭缓冲
        proxy_buffering off;
        proxy_read_timeout 600s;
    }
}
```

> SSE（`/api/chat`、`/api/jobs/*/events`）需要 `proxy_buffering off` 与足够长的读超时，否则前端会"卡住不出字"。

## 7. Docker

项目根目录提供 `Dockerfile`，`deploy/docker-compose.yml` 给出单服务编排：

```bash
docker compose -f deploy/docker-compose.yml up -d --build
docker compose -f deploy/docker-compose.yml logs -f
```

数据卷挂载到 `./data`；如完全离线，可先在联网机 `docker save` 镜像后导入。

## 8. 备份、恢复与升级

### 备份

网页「设置 → 下载完整备份 ZIP」会生成一致的 SQLite 快照，包含文献元数据、索引、会话和数据库设置，并打包 `files/` 中的文献原件。备份中可能包含数据库保存的凭据和私有文献，请妥善保管。项目的 `.env` 独立保存。

旧的 `GET /api/admin/backup` 仍可导出便于查阅的 JSON 元数据。如需保留日志和缓存，可停服务后复制整个数据目录。

### 恢复

1. 将 ZIP 解压到新的空目录，确认目录下有 `litvault.db` 和文献原件目录 `files/`（空库可能没有 `files/`）。
2. 在「设置 → 本地文献库」点击「浏览…」选择解压目录，核对登记文献和原件匹配数，保存并重启。也可以粘贴 `files/` 或 `litvault.db` 的绝对路径，页面会定位到所属文献库。部署环境可通过 `LITVAULT_DATA_DIR` 指定目录。
3. 检查文献数量，打开一篇原件并执行一次检索。需要切回原库时，停止服务并改回原数据路径。

### 手动迁移

先停止服务，将 `litvault.db` 和整个 `files/` 目录复制到同一个目标目录。数据库内含文献记录、索引、会话及数据库设置，`files/` 内含上传原件。正常停服后如仍有 `litvault.db-wal`，也与主库一起复制。SQLite 会重建 `litvault.db-shm`。

`pagecache/` 会按需重建。`logs/` 和 `exports/` 按需留存。若启用了登录，`initial_admin.txt` 是初始凭据提示，按需妥善保存。建议在目标库确认文献数量、原件及检索结果后，再清理旧目录。

### 升级

```bash
git pull            # 或覆盖代码包
pip install -r requirements.txt
# 重启服务；数据库表结构变更由 init_db() 幂等处理
```

升级前先下载完整 ZIP 或停服务复制 `data/`。从 schema 1 升到 schema 2 会在事务中重建全文索引，并保留文献 ID、片段 ID 和已有引用。

## 9. 从 MVP 演进到企业组件

| 组件 | MVP | 企业替换 | 改造点 |
| --- | --- | --- | --- |
| 关系库 | SQLite | PostgreSQL | `db.py` 查询方言、连接池；FTS5 → `pg_trgm`/`tsvector` 或 ES |
| 向量库 | NumPy 内存矩阵 | Milvus / PGVector | 实现 `VectorIndex.search/invalidate` 适配器 |
| 解析 | pypdf/pdfplumber | RAGFlow DeepDoc / MinerU / PaddleOCR | 替换 `pdf.extract_any` 输出契约 |
| 模型 | DeepSeek API / Ollama | vLLM/SGLang + OneAPI 网关 | `llm.py` 已走 OpenAI 兼容协议 |
| 重排序 | 无 | BGE-Reranker/BCE | 在 `hybrid_search` 融合后加 rerank |
| 对象存储 | 本地磁盘 | MinIO | 抽象 `FILES_DIR` 读写 |
| 认证 | 本地 Cookie | OA SSO / OIDC / LDAP | 替换 `AuthMiddleware` 与 `current_user` |
| 审计 | SQLite | 日志平台/SIEM | `db.audit` 增加转发 |

改造顺序建议：解析 → 存储 → 模型 → 编排 → 认证/审计，避免一次性重写。

## 10. 安全加固清单

- [ ] 仅内网可达；防火墙只放行反代端口。
- [ ] `AUTH_ENABLED=true`，删除或妥善保管 `data/initial_admin.txt`。
- [ ] 修改默认管理员口令；按需创建 `viewer` 账号。
- [ ] 高敏感文档设置 `confidentiality=secret` 并关闭 `allow_retrieval`。
- [ ] 定期检查审计日志与失败任务。
- [ ] 备份文件加密存放；备份介质与生产隔离。
- [ ] 上线前完成渗透测试、等保 2.0 测评、安管/法务评审。
- [ ] 如对外提供接口，增加网关限流、WAF 与请求体大小限制。
- [ ] 日志与备份保留期满足企业制度（审计要求 ≥6 个月）。

## 11. 常见故障

| 现象 | 排查 |
| --- | --- |
| 启动报 `ModuleNotFoundError: app` | 未设置 `PYTHONPATH=.`，或在错误目录启动 |
| 页面 404 / 空白 | 确认 `web/index.html` 存在；查看服务日志是否有静态目录挂载错误 |
| 上传后一直"处理中" | 文献详情看 job 错误；扫描件无文本层会提示 OCR；重启后失败任务可重试 |
| 问答没有引用 / 总是拒答 | 检查是否 `demo` 模式、检索阈值是否过高、文献是否 `allow_retrieval=1` |
| SSE 不出字 | 反代未关闭缓冲；或网络中间件缓冲流式响应 |
| DeepSeek 401/402 | Key 错误、余额不足、base_url 写错；用设置页"测试大模型" |
| 中文乱码（日志） | 控制台编码问题；设置 `PYTHONIOENCODING=utf-8`，不影响网页 |
| 检索结果相关性差 | 重建向量；确认 embedding 模型一致；调整 `retrieval.*` 参数；考虑加 rerank |
| 磁盘增长快 | 清理 `data/pages/` 页图缓存与旧备份；页图可安全删除，按需重建 |

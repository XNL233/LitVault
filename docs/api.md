# API 接口文档

- 基础地址：`http://127.0.0.1:8862`
- 内容类型：除上传与导出外均为 `application/json`
- 认证：默认关闭；设置 `AUTH_ENABLED=true` 后，登录成功返回 HttpOnly Cookie `litvault_session`，也可用 `Authorization: Bearer <token>`。除 `/api/health`、`/api/meta`、`/api/auth/status`、`/api/auth/login` 外均需认证。
- 错误：标准 FastAPI 错误体 `{"detail": "..."}`；状态码 400/401/403/404/409/413/500。
- 时间：ISO 8601 字符串（本地时区）。

## 1. 系统

### GET `/api/health`

```json
{"ok": true, "app": "文枢 LitVault", "version": "2.0.0", "mode": "demo", "database": true}
```

### GET `/api/meta`

```json
{
  "name": "文枢 LitVault",
  "slogan": "本地优先的科研文献知识库与 RAG 智能体",
  "version": "2.0.0",
  "mode": "demo",
  "demo": true,
  "llm": {"mode": "demo", "demo": true, "provider": "mock", "model": "", "label": "离线演示"},
  "auth_enabled": false,
  "max_upload_mb": 120,
  "questions": ["本知识库收录了哪些主题的文献？"],
  "disclaimer": "研究解读基于所引文献，重要结论请核对原文。"
}
```

## 2. 文献

### GET `/api/documents`

查询参数：

| 参数 | 类型 | 说明 |
| --- | --- | --- |
| `q` | string | 标题/作者/摘要/关键词模糊搜索 |
| `status` | string | `all/ready/processing/failed/archived/favorite` |
| `category` `collection` `tag` `year` `doc_type` | string/int | 过滤 |
| `favorite` `archived` | bool | 收藏、归档 |
| `sort` | string | `recent`（默认）/`oldest`/`title`/`year` |
| `page` `page_size` | int | 默认 1 / 12，最大 100 |

响应：

```json
{
  "items": [{
    "id": "doc_xxx", "title": "…", "authors": ["张三"], "year": 2023, "venue": "医学影像研究",
    "status": "ready", "progress": 100, "stage": "完成", "page_count": 2,
    "collection": "演示文库", "tags": ["图像"], "doc_type": "article",
    "confidentiality": "internal", "favorite": false, "archived": false,
    "has_summary": true, "file_url": "/api/documents/doc_xxx/file",
    "page_url": "/api/documents/doc_xxx/page/1",
    "meta": {"toc_count": 6, "has_summary": true, "summary_card": {}, "suggested_questions": [], "warnings": []}
  }],
  "total": 6, "library_total": 6, "page": 1, "pages": 1,
  "storage": {
    "engine": "SQLite",
    "database": "/path/to/data/litvault.db",
    "originals": "/path/to/data/files"
  }
}
```

### GET `/api/documents/{doc_id}/figures`

返回最多六张 PDF 关键图的图注、页码、裁剪范围及 PNG 地址。`region` 为空时展示整页预览。

### POST `/api/documents/upload`

`multipart/form-data`：

| 字段 | 说明 |
| --- | --- |
| `files` | 可重复，多文件 |
| `collection` | 合集名（可选） |
| `tags` | 逗号分隔标签（可选） |
| `confidentiality` | `public/internal/secret`，默认 `internal` |

响应：

```json
{
  "items": [
    {"id": "doc_xxx", "filename": "a.pdf", "status": "queued", "duplicate": false, "job_id": "job_xxx", "title": "…"},
    {"filename": "b.exe", "error": "不支持的文件类型"}
  ],
  "accepted": 1
}
```

### GET `/api/documents/{id}`

返回列表项全部字段，另加：`summary`（Markdown）、`summary_json`、`toc[]`、`file_url`、`page_url`、`meta`、`jobs[]`、`related[]`。

`summary_json`：

```json
{
  "card": {"question": "…", "method": "…", "data": "…", "findings": "…", "limitations": "…"},
  "suggested_questions": ["这篇文献的核心贡献是什么？"],
  "warnings": [],
  "generated_at": "2026-10-31T16:00:00+08:00",
  "mode": "demo", "model": "demo-extractive", "took_ms": 120
}
```

`related[]` 项：

```json
{"id": "doc_y", "score": 0.81, "title": "…", "year": 2022,
 "reasons": ["摘要语义相近", "2 个共同标签"],
 "doc": {"id": "doc_y", "title": "…", "authors": [], "year": 2022, "keywords": [], "collection": "演示文库"}}
```

### PATCH `/api/documents/{id}`

可改字段：`title, authors[], year, venue, doi, abstract, keywords[], tags[], categories[], collection, doc_type, confidentiality, allow_retrieval, favorite, archived, effective_date, expiry_date`。

`categories` 为自定义分类数组，可传空数组清除分类，传 `null` 切回自动分类。

### DELETE `/api/documents/{id}`

删除文献、分块、FTS 索引、摘要向量、任务与原始文件；返回 `{"ok": true}`。

### 其它

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/{id}/retry` | 重新解析，返回 `{"job_id": "..."}` |
| POST | `/{id}/reindex` | 重建该文献向量 |
| POST | `/{id}/refresh-summary` | 重生成摘要（后台任务） |
| GET | `/{id}/file` | 原文在线预览（`inline`） |
| GET | `/{id}/download` | 原文下载（`attachment`） |
| GET | `/{id}/page/{n}?w=1100` | 第 n 页 PNG，`w` 限制 400–2000 |
| GET | `/{id}/chunks?page&page_size` | 分块列表 |
| GET | `/{id}/export?fmt=md\|docx\|json` | 导出 |
| POST | `/bulk` | `{"ids": [], "action": "archive\|unarchive\|delete\|collection\|tags\|favorite\|unfavorite", "value": "..."}` |

## 3. 检索

### GET `/api/search`

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `q` | 必填 | 查询词 |
| `mode` | `hybrid` | `hybrid` / `keyword` / `vector` |
| `collection` `tag` `doc_type` | — | 过滤 |
| `year_from` `year_to` | — | 年份区间 |
| `favorite` `include_archived` | false | — |
| `doc_ids` | — | 逗号分隔，限定范围 |
| `top_k` | 8 | 1–30 |

响应：

```json
{
  "chunks": [{
    "chunk_id": "chk_xxx", "doc_id": "doc_xxx", "doc_title": "…", "authors": ["张三"], "year": 2023,
    "page": 1, "page_end": 1, "section": "1 引言", "text": "……", "snippet": "……<mark>保真</mark>……",
    "score": 0.0167, "kw_rank": 1, "vec_rank": 2
  }],
  "docs": {"doc_xxx": {"id": "doc_xxx", "title": "…", "authors": [], "year": 2023, "collection": "演示文库", "tags": [], "doc_type": "article"}},
  "confidence": 0.92,
  "terms": ["退化", "复原", "反应", "保真"],
  "took_ms": 42,
  "translated": true,
  "scope": {"collection": "", "tags": [], "doc_ids": []}
}
```

> `score` 为 RRF 融合原始分（量级约 0.01–0.03），前端展示时按结果集最大值归一化为相对分；跨查询比较请用 `confidence` 或相对排序。

> 中文查询 + 英文文献库：`live` 模式下后端会额外把 `q` 翻译成英文检索式并合并两路结果，`translated=true` 表示触发过；合并结果按片段去重并截取到 `top_k`，`confidence` 取两路最大值。

### GET `/api/search/suggest?q=`

返回 `{"items": [{"type": "文献|标签|关键词|问题", "text": "…", "doc_id": "…"}]}`。

### POST `/api/search/expand`

```json
{"q": "频率提示", "related": true}
```

```json
{
  "queries": ["眼底图像 修复 评价", "retinal image restoration"],
  "keywords": ["频率提示", "血管结构", "图像"],
  "related": ["Amadori 产物", "Strecker 降解"],
  "related_docs": [{"id": "doc_y", "title": "…"}],
  "mode": "demo"
}
```

### GET `/api/search/related/{doc_id}`

返回相关文献数组，字段同文献详情的 `related`。

### GET `/api/filters`

```json
{
  "collections": [{"name": "演示文库", "count": 6}],
  "tags": [{"tag": "图像", "count": 2}],
  "years": [2025, 2024, 2023],
  "types": ["article", "review", "standard"],
  "statuses": {"ready": 6, "processing": 0, "failed": 0, "archived": 0, "favorite": 0, "all": 6}
}
```

## 4. 问答

### POST `/api/chat`

请求：

```json
{
  "question": "频率提示如何影响眼底图像复原？",
  "conversation_id": null,
  "mode": "answer",
  "analysis": "methods",
  "category": "眼底",
  "focus_chunk": null,
  "doc_ids": [],
  "collection": "",
  "tags": [],
  "year_from": null,
  "year_to": null,
  "top_k": 8
}
```

`mode=compare` 时为多篇对比；`doc_ids` 非空时限定文献（详情页"基于本文提问"）。

响应为 `text/event-stream`：

```
event: meta
data: {"conversation_id":"conv_xxx","conversation_title":"…","question":"…","rewritten_query":"…","mode":"answer","confidence":0.71,"demo":true,"model":"demo-extractive","scope":{},"evidence":[{...}],"docs":[...],"disclaimer":"…"}

event: delta
data: {"text":"根据"}

event: done
data: {"conversation_id":"conv_xxx","message_id":"msg_xxx","answer":"完整回答","citations":[{"index":1,"doc_id":"doc_x","title":"…","page":1,"section":"1 引言","cited":true}],"latency_ms":812,"refused":false}
```

`evidence[]` 字段：`index, chunk_id, doc_id, title, authors, year, page, page_end, section, text（截断 1400 字）, score, cited`。

拒答时 `refused=true`，`answer` 为固定的"知识库中没有足够依据"提示，并附免责声明。判定综合三处：硬阈值内直接拒答、临界区 LLM 证据充分性审核为否、模型回答开头出现"没有足够依据/无法回答/资料中没有"等表述。

### 会话

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/conversations` | `{"items": [{"id","title","message_count","first_question","scope","updated_at"}]}` |
| GET | `/api/conversations/{id}` | `{"conversation": {...}, "messages": [{"role","content","citations":[],"created_at"}]}` |
| PATCH | `/api/conversations/{id}` | `{"title": "..."}` |
| DELETE | `/api/conversations/{id}` | 删除会话与消息 |

### 推荐

- `GET /api/chat/suggestions`：汇总已入库文献的推荐问题。
- `GET /api/chat/suggest?q=`：输入联想。

## 5. 设置

### GET `/api/settings`

```json
{
  "values": {"llm.provider": "deepseek", "llm.api_key": "", "llm.api_key.set": true, "retrieval.top_k": 8},
  "meta": [{"key": "llm.model", "label": "模型名称", "type": "string", "group": "llm"}],
  "llm": {"mode": "demo", "demo": true},
  "embedding": {"provider": "hash", "model": "hash-512", "dim": 512, "base_url": ""},
  "auth": {"enabled": false},
  "version": "2.0.0",
  "paths": {"data": "data"}
}
```

密钥字段返回空字符串并附加 `.set` 布尔；空值提交不会覆盖已保存密钥。

### PUT `/api/settings`

请求为扁平字典，仅接受白名单键：

```json
{"llm.provider": "deepseek", "llm.api_key": "sk-...", "retrieval.top_k": 10, "chat.disclaimer": "…"}
```

返回更新后的同 GET 结构。数值超出范围会被夹取。

### PUT `/api/settings/storage`

管理员可提交 `{"data_dir": "目录绝对路径"}` 选择已有库或为新库指定空目录，空字符串恢复默认路径。设置在下次启动时生效。进程环境显式指定数据目录时返回 409。

### POST `/api/settings/storage/browse`

从本机 Windows 页面打开系统文件夹选择器。返回 `{"directory": "目录绝对路径"}`，取消时为 `{"directory": null}`。选择后通过保存接口生效。

### POST `/api/settings/test-llm`、`/test-embedding`

```json
{"ok": true, "mode": "live", "provider": "deepseek", "model": "deepseek-flash", "latency_ms": 640, "message": "连接成功"}
```

### POST `/api/settings/reindex`

```json
{"all_docs": true}
```

提交全库重建向量任务，返回 `{"job_id": "..."}`。

## 6. 任务

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/jobs?status=&limit=` | 任务列表（含 `active` 标记与解析后的 payload） |
| GET | `/api/jobs/active` | 进行中的任务 |
| GET | `/api/jobs/{id}` | 单任务详情，附文献轻量信息 |
| GET | `/api/jobs/{id}/events` | SSE：每秒推送 `progress`，结束发 `done`，最长 600 秒 |

## 7. 统计与演示

### GET `/api/stats`

```json
{
  "counts": {"documents": 6, "ready": 6, "processing": 0, "failed": 0, "archived": 0, "favorite": 0,
             "pages": 12, "chunks": 37, "conversations": 1, "messages": 2, "questions": 3,
             "collections": 1, "tags": 17},
  "status_breakdown": {"ready": 6},
  "top_tags": [{"tag": "图像", "count": 2}],
  "recent_documents": [], "recent_conversations": [],
  "suggested_questions": [],
  "llm": {"mode": "demo", "demo": true, "model": "demo-extractive"},
  "embedding": {"provider": "hash", "model": "hash-512"},
  "storage": {"files_bytes": 0, "db_bytes": 0, "cache_bytes": 0},
  "app": {"name": "文枢 LitVault", "version": "2.0.0"}
}
```

## 8. 认证与管理

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/auth/status` | `{"enabled": false, "user": {...}}` |
| POST | `/api/auth/login` | `{"username","password"}`；成功设置 Cookie |
| POST | `/api/auth/logout` | 清除会话 |
| POST | `/api/auth/change-password` | `{"old_password","new_password"}`（需启用认证） |
| GET/POST | `/api/admin/users` | 用户列表 / 新建 `{"username","password","role","display_name"}` |
| POST | `/api/admin/users/{id}/password` | 重置密码 |
| DELETE | `/api/admin/users/{id}` | 删除用户（不能删自己） |
| GET | `/api/admin/audit?limit&page&action&actor&q` | 审计日志 |
| GET | `/api/admin/system` | Python/平台/SQLite/路径/数据量/模型状态 |
| GET | `/api/admin/backup` | 默认导出 JSON 元数据，使用 `?fmt=zip` 下载 SQLite 快照与文献原件 |
| POST | `/api/admin/vacuum` | SQLite VACUUM |

## 9. 报告书

报告接口需要管理员权限。单机免登录模式使用本机管理员身份。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/reports/templates`、`/api/reports/sources` | 列出卫健委和面上项目模板，以及当前可用的参考文献 |
| GET / POST | `/api/reports` | 查看草稿或新建草稿。创建时提交 `title`、`template`、`brief`、`source_ids`，可用 `basis_ids` 标记其中属于申请方的成果 |
| GET | `/api/reports/{id}` | 查看分章正文、写作提示、来源及修订号 |
| PUT | `/api/reports/{id}/setup`、`/api/reports/{id}/sections/{key}` | 修改项目材料或保存指定章节 |
| POST | `/api/reports/{id}/generate` | 返回后台任务编号，可按单章或整份草稿生成 |
| GET | `/api/reports/{id}/export` | 默认导出 Word，`fmt=md` 导出 Markdown |

## 10. 错误示例

```json
{"detail": "文件过大：单文件上限 120MB"}
```

```json
{"detail": "未登录或会话已过期"}
```

上传接口对单个文件的失败不返回 4xx，而是在 `items[]` 中给出 `{"filename", "error"}`，便于批量上传部分成功。

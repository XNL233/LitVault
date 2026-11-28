# 安全审计与威胁模型

本文记录 LitVault 2.0.0 的安全设计、已修复问题、残余风险与部署建议，供内网评审与渗透测试前自查使用。漏洞报告流程见 [.github/SECURITY.md](../.github/SECURITY.md)。

## 1. 资产与信任边界

| 资产 | 位置 | 敏感度 |
| --- | --- | --- |
| 文献原件（PDF/DOCX） | `data/files/` | 高：可能含未公开研究、患者图像、商业信息 |
| 文献文本、摘要、分块 | `data/litvault.db` | 高 |
| 会话问题与回答 | `litvault.db`（messages） | 中高：可能复述敏感片段 |
| 用户、会话、审计日志 | `litvault.db` | 高 |
| 模型 API Key | `.env` 或 `settings` 表 | 高 |
| 向量（哈希或远程） | `chunks.embedding` / 内存 | 中 |
| 导出物与备份 ZIP | `data/exports/`、下载 | 高 |

信任边界：

```
浏览器 ──HTTP(S)──> FastAPI（本机/反向代理） ──> SQLite / 文件系统
                                      └──> 云端 LLM / Embedding（可选出网）
```

- 默认部署把 FastAPI 视为**单用户本机服务**，不假设存在敌对网络。
- 一旦监听 `0.0.0.0` 或置于反向代理后，必须开启认证并按本文加固。
- 云端模型调用是**数据离开本机**的边界；是否允许由部署方决定。

## 2. 主要威胁与处置

| 威胁 | 场景 | 处置 |
| --- | --- | --- |
| 未授权访问 | 端口暴露到局域网且认证关闭 | 默认仅监听 127.0.0.1；Compose 绑定本机；文档强制开启认证 |
| 越权读取密级文献 | viewer 通过 ID 直接访问 secret 文献 | 列表、详情、文件、页图、分块、导出、检索、问答、统计统一按 `readable_confidentialities` 过滤；无权返回 404 |
| 会话劫持 | Cookie 泄露、token 落库 | token 仅存 SHA-256；HttpOnly + SameSite=Lax；HTTPS 下可强制 Secure |
| 登录爆破 | 弱口令、无限尝试 | 8 次/5 分钟按 IP 限流；不存在用户同样执行 PBKDF2，避免时序枚举 |
| CSRF | 第三方站点诱导管理员发请求 | 认证开启时写操作校验 Origin/同源；SameSite=Lax |
| XSS | 文献标题、模型输出注入 | 前端 marked + DOMPurify；CSP `script-src 'self' 'unsafe-eval'`（Vue 运行时编译需要，未开放 inline script）；回答渲染前净化 |
| 文件伪装/压缩炸弹 | 上传伪造 PDF/DOCX | 校验 PDF 文件头、DOCX ZIP 结构与解压总大小、文本编码；限制单文件大小 |
| 路径穿越 | 通过文件名读写任意路径 | 存储名由服务端生成；`original_path` 做 resolve + `is_relative_to` 校验；拒绝 Windows 保留名 |
| 敏感信息泄露到仓库 | `.env`、数据目录、日志被提交 | `.gitignore` 覆盖；CI 扫描疑似密钥；文档明确禁止 |
| 数据外发 | 使用云端模型处理涉密文献 | `/api/meta` 返回 egress 提示；README/SECURITY 显式说明；支持本地 Ollama/vLLM |

## 3. 已修复问题（2.0.0 审计）

| 级别 | 问题 | 修复 |
| --- | --- | --- |
| 高 | Docker Compose 绑定所有网卡且默认关闭认证 | 端口改为 `127.0.0.1:8862:8862`；注释强制说明开放前必须认证 |
| 高 | 密级字段未参与访问控制，viewer 可读 secret | 全链路密级过滤 + `enforce_doc_access` |
| 高 | 列表向普通用户返回数据库与原件绝对路径 | `storage` 路径仅 admin 返回 |
| 中 | `/api/settings` 向 viewer 返回本机绝对路径与内部向量服务地址 | 路径、存储位置与 `base_url` 仅 admin 可见 |
| 中 | `/api/jobs` 向任意登录用户暴露全部任务、文档标题与错误信息 | 任务列表、详情与进度流改为仅 admin |
| 中 | `X-Forwarded-For` 无条件信任，可绕过限流 | 仅在 `LITVAULT_TRUST_PROXY=true` 时读取，且取最后一段 |
| 中 | 会话 token 明文入库 | 改为 SHA-256 哈希，旧 token 失效 |
| 中 | 上传仅校验扩展名 | 增加文件头、ZIP 结构、解压大小、文本编码校验 |
| 中 | 无安全响应头 / 无 CSRF 校验 | 统一安全头 + 同源写操作校验 |
| 低 | 登录可时序枚举用户名 | 不存在用户也执行 PBKDF2 |
| 低 | 健康检查暴露 PID | 改为随机实例 ID |
| 低 | 初始口令总是落盘 | 仅随机生成时写 `initial_admin.txt`（0600） |
| 低 | viewer 可触发模型连通性测试 | 测试接口改为仅 admin |

## 4. 残余风险

1. **API Key 明文**：保存在 `.env` 或 SQLite，依赖磁盘加密与文件权限；未实现 KMS/密钥托管。
2. **备份包含敏感信息**：备份 ZIP 含数据库（用户、会话、密钥字段），下载后需加密保管。
3. **云端推理**：文献片段会离开本机；提示词无法保证模型不输出敏感内容。
4. **单机架构**：SQLite 无行级安全与多租户隔离；多用户共享一台实例时，管理员可读全部文献。
5. **文件解析**：PDF/DOCX 解析库仍可能被恶意构造文档消耗资源；建议在隔离环境预处理不可信文件。
6. **无速率限制的上传/检索**：除登录外，业务接口未做全局限流；公网部署应在网关限流。
7. **审计日志未签名**：具备数据库写权限者可篡改；生产环境应外送 SIEM。

## 5. 部署检查清单

- [ ] `AUTH_ENABLED=true`，使用强管理员口令，删除 `initial_admin.txt`
- [ ] 仅监听 `127.0.0.1` 或置于 HTTPS 反向代理之后
- [ ] `LITVAULT_COOKIE_SECURE=true`（HTTPS）
- [ ] `LITVAULT_TRUST_PROXY=true` 且代理覆盖客户端 `X-Forwarded-For`
- [ ] 限制 `MAX_UPLOAD_MB`，按需限制来源网段
- [ ] 涉密文献设为 `secret` 或关闭「允许检索」
- [ ] 云端模型仅用于非涉密内容；涉密场景使用本地模型
- [ ] 定期备份并加密存放，演练恢复
- [ ] 审计日志集中留存 ≥6 个月
- [ ] 上线前完成渗透测试与合规评审

## 6. 安全测试

`tests/test_security.py` 覆盖：

- 伪装扩展名（文本冒充 PDF、伪造 DOCX ZIP）被拒绝；
- 安全响应头存在；
- 会话 token 仅以 SHA-256 形式落库；
- 默认忽略 `X-Forwarded-For`；
- viewer 无法读取 secret 文献的列表、详情、下载、分块、导出与统计。

运行：

```bash
PYTHONPATH=. python -m pytest tests/test_security.py -q
```

# 安全策略

## 支持版本

| 版本 | 安全更新 |
| --- | --- |
| 2.0.x | ✅ 持续维护 |
| 1.x | ❌ 不再维护，建议升级 |

## 报告漏洞

请**不要**通过公开 Issue 披露安全问题。优先使用 GitHub 的
[Private vulnerability reporting](https://docs.github.com/en/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability)
（仓库 **Security → Report a vulnerability**）。

报告中请尽量包含：

- 受影响的版本与部署方式（本机 / Docker / 反向代理）
- 复现步骤、请求示例或最小 PoC
- 影响范围（数据读取、越权、拒绝服务、凭据泄露等）
- 是否已开启 `AUTH_ENABLED`、是否使用云端模型

我们会在 7 天内确认收到，并在修复发布后致谢（如你愿意署名）。

## 安全默认值

- 默认监听 `127.0.0.1`，Docker Compose 端口也只绑定本机。
- 默认关闭登录，仅适合单机个人使用。
- **对局域网或公网开放前必须**：
  - 设置 `AUTH_ENABLED=true`；
  - 设置强 `ADMIN_PASSWORD`（或使用首次启动生成的随机口令）；
  - HTTPS 部署时设置 `LITVAULT_COOKIE_SECURE=true`；
  - 反向代理后设置 `LITVAULT_TRUST_PROXY=true`，并确保代理会覆盖客户端传入的 `X-Forwarded-For`；
  - 不要把 `data/`、`.env`、`.litvault-storage.json` 暴露为静态目录。
- 文献密级支持 `public/internal/secret`；`viewer` 只能读取前两级，检索、问答、统计、导出均按密级过滤。

## 已知设计边界

以下不是漏洞，但部署前必须理解：

1. **数据外发**：使用 DeepSeek / OpenAI / 远程 Embedding 时，文献片段与问题会发送到对应服务。涉密数据应改用本地 Ollama / vLLM。
2. **凭据存储**：API Key 保存在本地 SQLite 或 `.env` 中，未做磁盘加密；请依赖操作系统账户权限与全盘加密。
3. **备份内容**：完整备份 ZIP 包含数据库（用户、会话、设置、密钥字段），应按敏感文件管理。
4. **单机架构**：SQLite 与进程内向量索引适合个人/小团队；多租户、高并发与强隔离需替换为企业组件。
5. **文件解析**：PDF/DOCX 解析依赖第三方库，恶意文档仍可能造成资源消耗；上传接口已限制大小并校验文件头，但不构成沙箱隔离。

## 安全加固清单（生产部署）

- [ ] 开启认证与 RBAC，删除或轮换默认管理员口令
- [ ] 仅通过 HTTPS 暴露，设置安全 Cookie 与反向代理安全头
- [ ] 限制上传大小与来源网段，按需关闭公开注册（本项目不提供注册）
- [ ] 定期备份并加密存放，验证恢复流程
- [ ] 审计日志接入集中日志/SIEM，保留 ≥6 个月
- [ ] 对高敏感文献设置 `secret` 或关闭「允许检索」
- [ ] 上线前完成渗透测试与合规评审

本项目是工程原型，**不构成等保、密评或医疗合规认证**。

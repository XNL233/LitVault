# 贡献指南

感谢你愿意改进 LitVault。本文说明开发环境、代码约定与提交方式。

## 开发环境

```bash
git clone <your-fork-url>
cd KnowledgeBase
python -m venv .venv
# Windows: .\.venv\Scripts\activate
source .venv/bin/activate
pip install -r requirements.txt
```

启动开发服务：

```bash
PYTHONPATH=. python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8862
```

前端为无构建 Vue 3 单页应用，修改 `web/assets/app.js` 或 `style.css` 后刷新浏览器即可；`web/index.html` 通过本地 vendor 文件加载依赖。

## 测试

```bash
PYTHONPATH=. python -m pytest tests -q
PYTHONPATH=. python -m compileall -q app
```

提交前请确保：

- 全部测试通过；
- 新增接口/参数有对应测试；
- 未引入真实 API Key、内网地址、个人路径、文献 PDF 或数据库文件；
- 修改安全相关逻辑时同步更新 `tests/test_security.py` 与 `docs/security.md`。

## 代码约定

- Python 3.11+，使用类型标注；后端保持 FastAPI + SQLite 的轻量结构，不引入重量级框架。
- 数据库变更必须写迁移（`app/db.py` 的 `SCHEMA_VERSION` 与 `_migrate_*`），不能只改 `CREATE TABLE`。
- 前端不引入构建链；新增依赖需放入 `web/assets/` 并说明来源与许可证。
- 用户可见文案使用中文；日志与异常避免输出密钥、完整路径或文献正文。
- 安全默认值优先：默认监听本机、最小权限、失败关闭（fail closed）。

## 提交信息

建议使用 Conventional Commits：

```
feat: 支持按密级过滤检索结果
fix: 修复 FTS 批量删除在受限环境的临时文件错误
docs: 补充数据目录迁移说明
security: 会话令牌改为哈希存储
```

## Pull Request

1. 从 `main` 拉分支，保持改动聚焦；
2. 描述问题、方案与验证方式（测试命令/截图）；
3. 涉及界面变化时附截图；
4. 确认没有提交 `.env`、`data/`、`.litvault-storage.json`、日志、真实文献或密钥；
5. 等待 CI 与维护者审查。

## 安全问题

不要公开提交漏洞细节，请按 [SECURITY.md](SECURITY.md) 私下报告。

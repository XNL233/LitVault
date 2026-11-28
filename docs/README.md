# 文档索引

本目录存放 LitVault 的设计、部署、验收与安全文档。建议按以下顺序阅读：

| 文档 | 内容 | 适合谁 |
| --- | --- | --- |
| [architecture.md](architecture.md) | 总体架构、模块职责、数据模型、检索与问答算法、安全模型、扩展点 | 接手研发、架构评审 |
| [api.md](api.md) | 全部 HTTP 接口的参数、响应示例、SSE 事件与错误码 | 前端联调、二次开发 |
| [deployment.md](deployment.md) | 离线安装、环境变量、Windows 服务/systemd、Nginx、Docker、备份升级、企业组件替换 | 运维、实施 |
| [acceptance.md](acceptance.md) | 验收指标、功能用例、评测集构建、试运行与交付物清单 | 项目验收、甲方评审 |
| [demo-script.md](demo-script.md) | 10 分钟演示脚本、话术与故障兜底 | 售前、汇报 |
| [security.md](security.md) | 威胁模型、已修复问题、残余风险、上线检查清单 | 安全评审、渗透测试 |
| [third-party-notices.md](third-party-notices.md) | 前端 vendor 与后端依赖的许可证说明 | 开源合规 |
| [eval-set.example.csv](eval-set.example.csv) | 检索评测集示例（问题 / 标准文献 / 标准关键词 / 是否应拒答） | 效果评测 |

## 其他位置

- 贡献指南：[.github/CONTRIBUTING.md](../.github/CONTRIBUTING.md)
- 安全报告：[.github/SECURITY.md](../.github/SECURITY.md)
- 行为准则：[.github/CODE_OF_CONDUCT.md](../.github/CODE_OF_CONDUCT.md)
- 变更记录：[CHANGELOG.md](../CHANGELOG.md)
- 文档截图：[images/](images/)

## 文档约定

- 路径统一使用正斜杠 `/`，确保在 GitHub、VS Code 与 MkDocs 中都能正确渲染图片与链接。
- 截图放在 `docs/images/`，文件名使用小写英文与连字符，例如 `dashboard.png`、`search-results.png`。
- 新增文档后，请在上表补一行，并在 README 的「项目结构」中保持目录树同步。

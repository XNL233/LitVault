# 第三方组件与许可

本项目自身以 MIT 许可发布（见 [LICENSE](LICENSE)）。以下为主要第三方组件及其许可，完整许可见各依赖包内文件。

## 前端（随仓库提供，无需构建）

| 组件 | 版本 | 许可 | 来源 |
| --- | --- | --- | --- |
| Vue.js | 3.5.x | MIT | https://github.com/vuejs/core |
| marked | 15.x | MIT | https://github.com/markedjs/marked |
| DOMPurify | 3.x | Apache-2.0 OR MPL-2.0 | https://github.com/cure53/DOMPurify |

前端文件位于 `web/assets/`，均保留原始版权声明。

## 后端（通过 requirements.txt 安装）

| 组件 | 用途 | 许可 |
| --- | --- | --- |
| FastAPI | Web 框架 | MIT |
| Uvicorn | ASGI 服务器 | BSD-3-Clause |
| Pydantic | 数据校验 | MIT |
| python-multipart | 表单上传 | Apache-2.0 |
| httpx | HTTP 客户端 | BSD-3-Clause |
| python-docx | Word 读写 | MIT |
| pdfplumber / pdfminer.six | PDF 文本与版面 | MIT |
| pypdf | PDF 元数据与书签 | BSD-3-Clause |
| pypdfium2 | PDF 页面渲染 | Apache-2.0 OR BSD-3-Clause |
| Pillow | 图像处理 | MIT-CMU |
| NumPy | 向量计算 | BSD-3-Clause |
| python-dotenv | 环境变量 | BSD-3-Clause |
| cryptography | 加密原语 | Apache-2.0 OR BSD-3-Clause |
| fpdf2（可选，演示 PDF 生成） | PDF 生成 | LGPL-3.0 |
| pytest（开发） | 测试 | MIT |

## 文档与模板

`docs/` 中的示例评测集、演示脚本为本项目原创。示例申报书模板仅用于说明排版结构，不随仓库分发原始模板文件；使用者应自行取得并遵守所在单位模板的使用要求。

## 模型服务

DeepSeek、OpenAI、Ollama 及其模型权重不随本项目分发，使用时应遵守各自的服务条款、隐私政策与模型许可。

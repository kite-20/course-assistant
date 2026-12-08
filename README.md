# 知页 · 课程资料智能学习助手

可在本地运行的课程 PDF 检索、原文问答与复习工具。按照课程组织资料，回答附带 PDF 物理页引用；支持检索消融对比和 MCP 工具调用。

Python / FastAPI / LlamaIndex / SentenceTransformers / FAISS / BM25 / SQLAlchemy / PostgreSQL / MCP。

![证据检索与排名诊断](docs/images/retrieval-desktop.png)

## 已实现

- PDF 后台检查与逐页提取，LlamaIndex 章节分块，保留课程、文档、章节、物理页、原文偏移与提取批次。
- FAISS 向量与独立 BM25 召回、RRF 融合、证据特征重排；网页可切换 vector / bm25 / rrf / hybrid，并查看两路排名、阶段耗时与引用。
- 模型选择原文，程序校验引用、来源版本和原句一致性；区分完成、证据不足及模型故障。
- PostgreSQL 持久化知识分块、向量、快照与检索/问答轨迹；学习记录与原有备份流程使用 SQLite。
- 官方 MCP SDK 的 stdio 和 Streamable HTTP，提供课程、检索、问答、结果与填空练习工具，含参数校验、共享调用预算、并发和总期限。
- 填空练习、复习记录、原文预览与本地整库备份；答案在提交前不返回。
- 固定语料与模型指纹的四路检索评测，逐题证据评分、拒答统计、保留集、延迟与失败分开报告。

实际验收记录见 [发布验证](docs/release-verification.md)、[测试说明](docs/testing.md) 和 [真实课程评测摘要](docs/validation/local-real-summary.json)。运行方法与边界以本 README 和这三份文件为准。

后续问答改进、开发集配对结果与本版验证见 [问答改进记录](docs/qa-improvement.md)。旧版 100 题成绩作为基线保留，本版开发集成绩与旧保留集成绩分别报告。

QA v3 开发集完整证据覆盖为 46/64，相比上一版 43/64 改善 3 题、覆盖退步 0 题；无依据题拒答 16/16。仍有 18 道可答题未完整覆盖金标准，尚未独立盲审。QA v3 源码在 Windows 与 Linux 各通过 399 项测试；该记录对应当时的代码快照。

新资料冻结题集另含 40 题：28 道可答题中，hybrid Top-5 完整证据命中 24/28，最终完整标准证据覆盖 10/28；12 道无依据题拒答 10/12，10 道跨页题最终完整证据覆盖 0/10。题集在开发阶段编制，独立人工复核尚未完成；检索命中不能当作答案准确率。详情见 [新资料评测](docs/evaluations/new-document-2026-12-07.md)。

当前公开版本调整了文档与运行工具路径，应用中的检索、候选选择、提示词和评分逻辑保持 QA v3 实现。版本区别与复核记录见 [公开版本说明](docs/public-version.md)。发布与演示步骤见 [GitHub 发布指南](docs/github-release.md)。

## 快速启动

建议 Python 3.12，至少 Python 3.11。Windows：

```powershell
.\setup.ps1
.\start.ps1
```

Linux / macOS：

```bash
python -m venv .venv
.venv/bin/python -m pip install torch==2.15.0 --index-url https://download.pytorch.org/whl/cpu
.venv/bin/python -m pip install -r requirements-dev.txt
cp .env.example .env
.venv/bin/python run.py
```

浏览器访问 `http://127.0.0.1:8766/`。CPU 轮子命令适用于已提供该版本轮子的系统；其他架构应选择兼容的 PyTorch 安装方式。默认仅监听本机，同一学习目录运行一个应用进程。

默认 Embedding 为 `BAAI/bge-small-zh-v1.5`，首次检索下载公开权重。离线使用完整模型目录并配置 `RAG_EMBEDDING_MODEL`、`RAG_LOCAL_FILES_ONLY=1`。CPU 推理默认 4 线程，可设置 `RAG_CPU_THREADS=1..32`。模型下载不发送课程原文。

本机真实课程评测使用已有的 `BAAI/bge-large-zh-v1.5`；默认 small 模型便于试用，两者的成绩不能混用。复验需匹配报告中的实际模型、权重指纹和配置。

原文问答使用本地 Ollama 的 `qwen2:1.5b`：

```bash
ollama pull qwen2:1.5b
ollama serve
```

Ollama 已运行时无需重复启动。模型不可用会返回明确故障，不能算作正确拒答。PDF 图片预览需要 PATH 中的 `pdftoppm` 或 `PDFTOPPM_PATH`；Docker 已安装 Poppler。扫描件可预览，当前不含 OCR。

## 使用与导入

1. 创建课程，上传文字版 PDF，等待逐页提取。
2. 在“证据检索”比较四种排序；在“课程问答”提问。
3. 点击引用回到物理页。PDF 印刷页码可能与物理页码不同。
4. 通过填空和复习流程记录学习情况。

内置示例与可再生成的开发题集可以直接导入：

```bash
python tools/import_documents.py benchmark/suite.json
```

自有资料清单包含 `course_name` 和 `documents: [{"path": "lesson.pdf"}]`，路径相对清单所在目录；可附加 `sha256` 做完整性校验。脚本通过正式 HTTP 上传接口导入，验证重复文件与提取状态。`--skip-index` 可延后昂贵的首次向量索引。

私人课程文件、来源绝对路径、数据库、模型缓存和 `.env` 不在公开包中。公开开发集为 **20 份 / 80 页 / 100 题**，只用于复现流程，不能代替真实课程效果。

## 数据库与容器

默认使用 SQLite 开发存储，便于直接试用。启用 PostgreSQL：

```bash
docker compose up -d postgres
```

在 `.env` 配置 `RAG_DATABASE_URL`，格式见 `.env.example`。知识表由启动流程自动建立。全部容器部署：

```bash
docker compose up --build -d
```

应用位于 `http://127.0.0.1:8766/`，容器通过 `host.docker.internal:11434` 使用宿主 Ollama。首次构建和模型下载需联网；Linux 宿主模型服务需允许容器连接。示例数据库口令用于本地开发，自行部署应配置口令。

数据库边界：SQLite 保存课程、PDF 页、学习与主问答记录；PostgreSQL 保存知识分块、向量、快照与检索/问答镜像。当前不提供双库分布式事务。页面备份包含 SQLite 学习库与 PDF，PostgreSQL 需单独 `pg_dump`；知识索引可由原资料重建。

## API 与 MCP

接口文档：`http://127.0.0.1:8766/docs`。主要接口：

| 接口 | 用途 |
|---|---|
| `POST /api/courses` | 创建课程 |
| `POST /api/courses/{id}/documents` | 上传、检查和提取 PDF |
| `POST /api/rag/courses/{id}/index` | 显式重建课程索引 |
| `POST /api/rag/courses/{id}/search` | `question`、`mode`、`top_k` |
| `POST /api/courses/{id}/questions` | 创建问答任务，返回 202 |
| `GET /api/courses/{id}/questions/{job}` | 回答、证据、引用或故障 |
| `GET /api/rag/courses/{id}/history` | 检索与回答轨迹 |
| `POST /api/courses/{id}/exercises` | 生成填空 |

写请求需带当前 `X-Library-Generation`，可从 `/api/backups/status` 获取；网页、导入脚本和 MCP 已处理。

先启动 API，再启动 MCP：

```bash
python run_mcp.py
python run_mcp.py --transport streamable-http --port 8767
```

两条命令为两种启动方式。HTTP 地址 `http://127.0.0.1:8767/mcp`，客户端模板见 `mcp-client.example.json`。

工具为 `list_courses`、`search_course`、`ask_course`、`get_question`、`generate_exercises`。默认共享每分钟 60 次调用、最多 2 并发、150 秒总期限（含排队），超时不撤销已持久化任务；练习通过同一 `request_id` 复用结果。

## 测试与评测

```bash
python tools/check.py
python tools/evaluate_hybrid.py --data work/demo-eval --output work/demo-report
npm ci
npm run test:browser
```

回归测试默认验证旧业务与新增后端；混合测试使用可解释的小向量夹具，真实语义效果通过实际 Embedding 评测验证。设置 `TEST_POSTGRES_URL` 到专用测试库可执行真实 PostgreSQL 测试，测试会建立知识表并写入测试快照和轨迹。

真实私有语料的评测入口：

```bash
python tools/evaluate_local.py --suite path/to/suite.json --data work/real-eval --output work/real-report --answers
```

题集、文档哈希和证据必须先冻结；新运行使用新的空目录。报告分开统计完整证据命中、最终回答覆盖、无依据拒答、错误完成和故障。公开报告不含私人原文。可复现方法和局限见测试说明。

## 边界与讲解

默认重排为 `weighted-evidence-features-v1`，不是神经重排。可配置 `RAG_RERANKER_MODEL` 使用真实 CrossEncoder，但未实测的模型不能算作本次效果。引用一致不保证语义正确，小模型仍可能漏选或错选原文。

该项目适合单用户、单进程、本机使用，不含账户权限、OCR、多副本高可用或多轮 Agent 规划。首次 CPU 索引较慢，不能将小规模本机测试宣传为线上容量。依赖审计只覆盖报告声明的范围。

结构与权衡见 [技术结构](docs/architecture.md)，演示与面试讲解见 [面试指南](docs/interview-guide.md)。第三方资产说明见 `THIRD_PARTY.md`；仓库未选择开源许可证，发布前应确认原代码和资料的授权。

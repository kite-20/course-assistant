# 测试与评测

问答修订增加了目录拦截、注解对象与关系校验、分层候选和独立标注检查回归。QA v3 源码在 Windows 与 Linux 各 399 项通过，0 失败、0 跳过，均执行真实 PostgreSQL 测试。详细证据及开发集配对结果见 [问答改进记录](qa-improvement.md)。公开版本的工具路径调整及复核范围见 [版本说明](public-version.md)；下文保留基线测试与 100 题评测方法。

## 回归测试

```bash
python tools/check.py
```

入口强制原有业务回归使用 `legacy` 检索，新增后端测试显式启用混合模式，清除继承的生产知识数据库地址。临时目录独立创建在系统临时位置，避免 Windows 深层项目路径和共享 pytest 临时目录权限问题；JUnit XML 保存在 `work/check-*/tests.xml`。

测试覆盖课程、上传、损坏/加密 PDF、逐页提取、原文搜索、问答与证据校验、填空、复习、备份恢复、提取批次失效、检索课程隔离、FAISS/BM25/RRF/重排、知识快照事务、MCP 参数和资源限制、私有文件打包排除、导入预检及真实重复上传判断。

`docs/plan-round15.md`、`docs/plan-round16.md` 和 `docs/evaluations/round15/frozen/` 是原有封存协议测试所需的历史夹具，保留其原始摘要；其中旧的默认检索或停服说明只适用于历史试验，不代表当前运行配置。

混合单元测试使用显式的三维小向量，便于构造确定的排序和课程隔离；这些不是语义效果评测。设置 `TEST_POSTGRES_URL` 到专用 PostgreSQL 测试库，运行实际建表、快照持久化及轨迹读写。没有该配置时该项跳过，不能宣称 PostgreSQL 已通过。

## 实际 HTTP、浏览器与 MCP

启动应用后：

```bash
python tools/smoke_api.py --output work/http-report.json
npm ci
npm run test:browser
python tools/smoke_mcp.py --course COURSE_ID --document DOCUMENT_ID --output work/mcp-report.json
```

浏览器脚本通过正式 API 准备内置示例及空白隔离课程；验证四种模式、物理页引用、课程切换清空与 1440/768/390 宽度布局，截图存入 `work/release-browser`。Windows 默认 Edge；其他系统需先安装 Chromium：`npx playwright install chromium`。可通过 `BROWSER_CHANNEL`、`COURSE_API_URL` 和 `BROWSER_EVIDENCE` 配置。

HTTP MCP：启动 `python run_mcp.py --transport streamable-http --port 8767`，再运行 `python tools/smoke_mcp_http.py --output work/mcp-http.json`。stdio 烟测包含发现工具、实际检索、问答、填空以及非法参数拒绝。HTTP 烟测包含协议初始化、工具发现与课程调用。并发、排队期限与调用预算另由确定性异步测试验证。

```bash
python tools/load_smoke.py --course COURSE_ID --output work/load.json
python tools/warm_indexes.py --course COURSE_ID --output work/warm.json
```

负载探测仅发送 24 次热索引请求，客户端并发 8；服务限制两个检索并发，因此 429 是预期的有界拒绝。报告完整展示 200/429 数量，不能将低成本拒绝请求混入延迟后宣传为成功吞吐。

## 真实课程题集

本机只读课程资料副本共 45 份 PDF、2404 个物理页。从中选取操作系统 4 份、SSM 16 份，共 20 份、573 页。首次评测前冻结 100 道题，80 可答、20 无依据；预先划分 development 80 题、test 20 题。每道正例绑定完整引文、文档和物理页，重复同文证据须预先登记替代页。

本次 80 道正例均为单页单条金标准，未覆盖跨页与多证据问答。程序虽支持多条事实评分，本次实际数据不能证明这类问题的效果。

实际命令：

```bash
python tools/evaluate_local.py --suite path/to/suite.json --data work/new-data --output work/new-report --answers
```

评测使用独立 SQLite 学习与知识库，不修改生产 PostgreSQL。读取源 PDF 并校验 SHA-256、物理页数和每条金标准引文；检查四种方案使用相同资料版本和 Embedding 指纹。记录 app 与评测脚本摘要，运行期间代码改变则拒绝发布该次报告。

- vector：仅用原查询向量进行排序。
- bm25：仅用稀疏排名进行排序，使用公开的缩写/公式名扩展。
- rrf：两路各最多 24 个候选，以 `1/(60+rank)` 融合，不执行重排。
- hybrid：RRF 后执行默认证据特征重排。未开启神经 CrossEncoder。

当前检索 API 为统一诊断会计算两路候选与向量相似度，即使最终选择单路排序。模式对比隔离的是**排序贡献**，总延迟不是纯 BM25 或纯 FAISS 算法的独立成本。各问题轮换模式运行顺序；冷索引耗时单独报告。机器同期运行发布验证任务，延迟结果仅供本机参考。

## 指标与局限

Top-5 完整命中要求全部金标准事实位于正确文档/物理页返回分块中；忽略空白后须包含完整引文。事实召回按已命中金标准事实数计算；MRR 使用首次命中事实的位置。nDCG 按唯一事实累积，按金标准页聚合事实数构造理想排序并上限为 1，属于本项目明确规定的证据指标。重复分块不重复计分。报告 Wilson 95% 区间、题型及开发/保留集分项。

实际问答另报：可答题最终所选原文是否完整覆盖金标准、可答题误拒、无依据题拒答、无依据题错误完成、服务或校验失败。引用命中、原文选择覆盖和人工语义正确率是不同指标；程序不会自动给出独立人工正确率。

题集在开发阶段编制并逐条核对引文，尚未独立盲审；部分负例属于明显域外或版本特有问题，难度有限。相同事实可能有未标注的等价表述，严格引文评分可能漏记。573 页课件不能代表更大语料，20 道保留题的区间很宽，不支持泛化性能结论。

另外开展了 40 题新资料冻结测评，包含跨页证据与资料内难负例。该测评同样未经独立人工标注与语义盲审，完整覆盖结果和失败分析见 [新资料评测](evaluations/new-document-2026-12-07.md)。

公开仓库保留方法、代码、冻结题集摘要与汇总指标；私人 PDF、来源路径、完整问题和原文答案留在本地。附带的 20 份 80 页开发示例可完整复现流程，但不复现私有语料成绩。另行复验私有成绩需要有权访问同一批文件和冻结题集。

## 依赖与发布

`tools/audit_dependencies.py` 查询 PyPI 指定版本的公开漏洞记录，覆盖全部直接固定依赖和选定运行依赖；不覆盖完整传递依赖图，也不证明不存在漏洞。Docker 独立安装依赖并执行 `pip check`，用于排除本机 Anaconda 全局环境的干扰。

GitHub Actions 配置了 Python 3.12、PostgreSQL、全量回归和 Docker 构建。仓库未推送前只能确认配置存在，本机容器运行通过不等于 GitHub Actions 已运行。

`tools/package_github.py` 采用白名单、敏感路径扫描、逐文件 SHA-256 与 ZIP CRC 检查，排除 `.env`、学习数据库、模型、私人课件和本地中间报告。公开快照应在新的目录中再次独立跑测试。

QA v3 本轮完整 Dockerfile 构建遇到 Docker Hub 基础镜像元数据连接超时。新版代码已在本机旧版预装依赖的容器上执行运行验收，不能替代重新安装依赖的完整构建；详情见本版问答改进记录。

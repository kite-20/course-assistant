# 独立标注与盲审

当前真实题集在开发阶段编制。固定划分、引文逐字一致和程序回归均不能替代独立人工标注。已经查看过的旧 test 集不再作为后续改进的盲测集。

## 新题集流程

1. 由没有看过模型答案的同学先阅读资料，独立提出问题和证据。开发者不能代填“独立审查通过”。
2. 至少覆盖跨页两条证据、相邻条件不同、同名 API、否定条件、数字单位、资料内错误前提和难负例。不要只用明显域外问题。
3. 按 `evaluation/independent-review.template.json` 记录物理页、完整引文和可替代出处；无依据题也要说明检查范围及为何不足。
4. 第二名审查者在不看模型输出的情况下确认可答性、证据完整性和替代表述。保留分歧与裁决记录，不覆盖原始标注。
5. 冻结新版本的题集、资料摘要、评分口径和模型配置后再运行。公开报告使用匿名审查编号，真实姓名和私人原文保留在本地。
6. 完整证据覆盖、回答相关性、完整性、误拒和系统故障分别统计。模型引用了真实原文，仍可能没有回答所问关系。

## 现有结果的边界

QA v3 的修订对照使用旧 development 集，不能宣称取得了新的独立测试集正确率。之后的 [40 题新资料测评](evaluations/new-document-2026-12-07.md) 补充了跨页自动测量，但题目仍在开发阶段编制，独立人工复核尚未完成。该题集已用于分析，后续修复应将其视为回归集，再另取新保留集验证。

模板是空白标注材料，不是已完成的数据集，也不会被自动计入评测成绩。

## 可执行检查

将空模板复制到本地私有目录，填写 `course_name`、带时区的 `created_at`、两名匿名审查编号及 `documents`。文档字段为 `filename`、相对模板的 `path`、SHA-256 `sha256` 和物理页数 `physical_pages`。

`cases` 中每题使用模板的 `case_fields` 结构。每个 `required_facts` 字符串与同位置的 `gold` 对应，不能把多条必需事实塞进 `alternatives`；替代证据只表示同一事实的其他出处。所有题记录 `checked_document_scope`，无依据题还需填写检查理由。跨页题至少包含两个不同物理页的事实。

第一、第二份逐题审查记录填写各自的 `reviewer_id`、`decision`（`accept` 或 `disagree`）及带时区的 `reviewed_at`。存在分歧时保留 `disagreement` 文字，由第三个审查编号填写 `adjudication`，记录 `decision: accept`、`reason` 和 `reviewed_at`。工具不会代填这些记录，也不能验证编号背后的人是否独立。

全部完成后，由标注者将状态改为 `READY_FOR_FREEZE`，先运行：

```bash
python tools/validate_independent_review.py path/to/private-review.json
python tools/validate_independent_review.py path/to/private-review.json --suite-output path/to/new-frozen/suite.json
```

第一条只检查标注记录与字段完整性；空白模板应返回 `NOT_READY`。第二条额外核对实际文档哈希，在新文件中导出可运行题集并记录原标注文件哈希，保留原文件，拒绝覆盖已有题集。导出的全部题目使用新报告的 `test` 划分，不与旧保留集拼接。文档页数和引文真实性还会在评测导入时核对。

冻结后按 README 的 `tools/evaluate_local.py --suite ... --data ... --output ... --answers` 入口运行，资料与报告都使用新目录。一次测完、保留完整失败记录，之后再按模型未见的人工判定分别复核相关性、完整性与条件是否成立。工具输出 `METADATA_VALID` 只说明元数据检查通过。

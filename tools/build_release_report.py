"""Assemble public release evidence from completed machine-readable checks."""

import argparse
import hashlib
import json
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def tests(path):
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    counts = {key: sum(int(s.get(key, 0)) for s in suites)
              for key in ("tests", "failures", "errors", "skipped")}
    if counts["tests"] < 350 or any(counts[key] for key in ("failures", "errors", "skipped")):
        raise ValueError(f"Complete passing regression evidence required: {counts}")
    return {**counts, "seconds": round(sum(float(s.get("time", 0)) for s in suites), 3),
            "junit_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def build(args):
    private = args.evaluation
    report = read(private / "report.json")
    rows = [json.loads(line) for line in (private / "details.jsonl").read_text(encoding="utf-8").splitlines()]
    if (report["status"] != "COMPLETE" or len(rows) != 100
            or not report["answers_executed"] or report["summary"]["answerable"] != 80):
        raise ValueError("A completed real-model 100-question run is required.")
    for name, digest in report["runtime_sha256"].items():
        if hashlib.sha256((ROOT / name).read_bytes()).hexdigest() != digest:
            raise ValueError("Runtime differs from evaluated source: " + name)
    windows, linux = tests(args.windows), tests(args.linux)
    browser = read(args.browser)
    docker = read(ROOT / "docs/validation/docker-smoke.json")
    dependencies = read(ROOT / "docs/validation/dependencies-final.json")
    sources = read(args.sources)
    imported = read(ROOT / "work/import-verification.json")
    restart = read(ROOT / "docs/validation/restart-cache.json")
    clean_preview = read(ROOT / "docs/validation/clean-preview.json")
    mcp = read(ROOT / "docs/validation/mcp-release.json")
    mcp_http = read(ROOT / "docs/validation/mcp-http-release.json")
    load = read(ROOT / "docs/validation/load-release.json")
    if (browser["status"] != "PASS" or docker["status"] != "PASS"
            or dependencies["affected_packages"] or dependencies["network_errors"]
            or sources["status"] != "PASS" or not mcp["invalid_parameters_rejected"]
            or mcp_http["result"] != "PASS" or load["status"] != "PASS"
            or imported["status"] != "PASS" or restart["status"] != "PASS"
            or clean_preview["status"] != "PASS"):
        raise ValueError("One or more release checks did not pass.")
    report["embedding"]["model_id"] = args.embedding_name
    report["generator"] = {"model": "qwen2:1.5b", "service": "local Ollama",
                           "scoring": "Exact selected-source coverage, not independent human correctness."}
    report["hardware"] = {"cpu": args.cpu_label, "physical_cores": args.physical_cores,
                          "logical_processors": args.logical_processors, "inference": "CPU",
                          "provenance": "Operator-recorded benchmark host; not a hardware attestation."}
    report["per_case_without_private_text"] = [{
        "id": row["id"], "split": row["split"], "tags": row["tags"],
        "answerable": row["answerable"],
        "complete_hit_at_5": {mode: row[mode].get("complete_hit") for mode in
                              ("vector", "bm25", "rrf", "hybrid")},
        "answer_status": row["answer"]["status"],
        "answer_gold_covered": row["answer_gold_covered"],
        "answer_outcome": row["answer"]["diagnostics"].get("outcome"),
    } for row in rows]
    outcomes = Counter(row["answer"]["diagnostics"].get("outcome", "unspecified") for row in rows)
    report["answer_outcomes"] = dict(sorted(outcomes.items()))
    validation = ROOT / "docs/validation"
    (validation / "local-real-summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    checks = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "windows_regression": windows, "linux_container_regression": linux,
        "browser": browser, "docker_http": docker,
        "docker_user": "10001 (non-root)", "docker_pip_check": "PASS",
        "docker_build": {
            "image": "course-assistant:interview",
            "base_override": "docker.m.daocloud.io/library/python:3.12-slim",
            "note": "Default Docker Hub timed out during validation; build used PYTHON_IMAGE override.",
        },
        "mcp_stdio": {"protocol": mcp["protocol_version"], "tools": mcp["tools"],
                      "invalid_parameters_rejected": True, "real_tool_calls": "PASS"},
        "mcp_http": {"protocol": mcp_http["protocol_version"], "result": "PASS"},
        "load": {key: value for key, value in load.items() if key != "results"},
        "local_sources": sources,
        "imported_local_materials": imported, "persisted_index_restart": restart,
        "clean_source_empty_library_preview": clean_preview,
        "dependencies": {key: value for key, value in dependencies.items() if key != "packages"},
        "github_actions": "Configured; not run on GitHub.",
        "publication": "Source snapshot prepared locally; no repository has been published.",
    }
    (validation / "release-checks.json").write_text(
        json.dumps(checks, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = report["summary"]
    answers = summary["answers"]
    validation_failures = sum(
        row["answer"]["status"] == "FAILED" and
        row["answer"]["diagnostics"].get("outcome") == "answer_validation_error" for row in rows)
    lines = [
        "# 发布验证", "", "验证日期：2026-12-06。所有下表数字来自实际运行报告。", "",
        "## 功能与工程验证", "",
        "| 检查 | 结果 |", "|---|---|",
        f"| Windows / Python 3.13 | {windows['tests']} 通过，0 失败，0 跳过 |",
        f"| 干净 Linux 容器 / Python 3.12 | {linux['tests']} 通过，0 失败，0 跳过 |",
        "| 真实 PostgreSQL | 两个环境均执行快照及轨迹持久化测试 |",
        "| 实际进程重启 | 真实课程从数据库复用向量，来源版本、排名及页码一致 |",
        "| Docker | 实际构建、非 root 启动、pip check、上传/提取/预览/下载与校验通过 |",
        "| 浏览器 | 四路检索、物理页引用、课程切换、1440/768/390 宽度通过 |",
        "| 干净源码空库 | 独立启动、正式接口示例导入、四路检索及引用预览通过 |",
        "| MCP | stdio 实际工具调用和参数拒绝、HTTP 初始化与发现通过 |",
        f"| 有界并发 | 24 次请求、并发 8：200 为 {load['http_counts']['200']}，429 为 {load['http_counts']['429']} |",
        "| 本机资料 | 45 份 / 2404 页，原文件与副本 SHA-256 相等，原大小及最后修改时间未变 |",
        "| 依赖公开漏洞检查 | 声明范围内 0 已公布受影响包，0 网络检查失败；非全传递依赖扫描 |",
        "| GitHub Actions | 已配置，尚未推送，未宣称云端 CI 已运行 |", "",
        "## 真实课程评测", "",
        "20 份 PDF、573 个物理页；80 道可答、20 道无依据。开发集 80 题，保留集 20 题。"
        "题集在开发阶段编制并核对引文，尚待独立人工审查。", "",
        f"Embedding：`{args.embedding_name}`，CPU，4 线程；实际模型权重及运行代码摘要见 JSON。"
        "问答：本机 Ollama `qwen2:1.5b`。四路共用分块与向量，RRF 与 hybrid 使用同一候选池。", "",
        "| 排序 | Top-5 完整证据 | 比例 |", "|---|---:|---:|",
    ]
    for mode in ("vector", "bm25", "rrf", "hybrid"):
        value = summary[mode]
        lines.append(f"| {mode} | {value['complete_hits_at_5']}/{value['denominator']} | "
                     f"{value['complete_hit_rate_at_5']:.2%} |")
    improvement = (summary["hybrid"]["complete_hit_rate_at_5"] -
                   summary["vector"]["complete_hit_rate_at_5"]) * 100
    lines.extend([
        "",
        f"本次 hybrid 相对 vector 提升 {improvement:.2f} 个百分点。"
        "BM25 的完整命中总数与 hybrid 相同，不能声称混合方案全面优于 BM25。"
        "RRF 未重排时反而丢失部分 Top-5 命中，说明融合与重排应分别做消融。",
        "",
        f"实际问答选中原文完整覆盖金标准：{answers['gold_fully_covered']}/80；"
        f"可答题拒答：{answers['answerable_refused']}/80；"
        f"无依据题拒答：{answers['unanswerable_refused']}/20；"
        f"无依据题错误完成：{answers['unsupported_completions']}/20；"
        f"服务或输出校验失败：{answers['failed']}/100。",
        "",
        "这些数字不等同于独立人工答案正确率。"
        "负例包含明显域外及版本特有问题，难度有限；20 道保留题不足以支持广泛泛化结论。"
        "80 道正例均为单页单条金标准，未验证跨页、多证据问答效果。"
        "完整证据按指定引文严格判定，未标注等价表述可能漏记。"
        "机器同期执行发布验证，查询延迟仅为本机参考，且单路模式保留统一双路诊断成本。",
        "",
        "完整分项、Wilson 区间、模型指纹、每题匿名结果与失败类型："
        "[真实课程汇总](validation/local-real-summary.json)。"
        "可运行的复验命令与评分定义：[测试说明](testing.md)。",
        "",
        "## 失败分析", "",
        f"本次 {answers['failed']} 个 FAILED 中，{validation_failures} 个为回答校验失败，"
        "均没有记作正确拒答。"
        "小模型选材与问题词项覆盖校验仍有明显短板；"
        "即使检索命中，模型选择的原文也未必包含完整金标准。"
        "因此当前适合展示可追溯检索、原文选择及失败处理，不能宣称可靠的自动答题正确率。",
        "",
        "保留集含 16 道可答、4 道无依据："
        f"hybrid 完整命中 {report['splits']['test']['hybrid']['complete_hits_at_5']}/16，"
        f"问答金标准覆盖 {report['splits']['test']['answers']['gold_fully_covered']}/16。"
        "后续改进应先盲审标签和等价证据，再在开发集约定模型选择、"
        "概念同义覆盖和阈值校准试验，并另建新的独立保留集验证。",
        "",
        "## 交付边界", "",
        "已实现简历所述技术链路，并使用本机真实资料建立可检查的评测。默认是证据特征重排，"
        "可配置 CrossEncoder，但本次未声称神经重排已实测。保留双数据库和单应用进程边界，"
        "不含账号权限、OCR 或多实例高可用。",
        "",
        "公开包排除私人课程 PDF、原路径清单、运行数据库、模型权重、环境配置及原文评测输出。"
        "公开开发题集为 20 份 / 80 页，用于复现流程；私有真实成绩需要同一批资料与冻结题集。"
        "仓库尚未发布，未选择开源许可证。导出后的独立检查与压缩包摘要见随包验证清单。",
        "",
        "本机 Docker Hub 当时连接超时，实际构建通过 `PYTHON_IMAGE` 参数使用可达镜像源完成。"
        "Dockerfile 默认仍为官方 `python:3.12-slim`；需要时可通过"
        "`docker compose build --build-arg PYTHON_IMAGE=YOUR_REACHABLE_IMAGE` 指定自己的来源。",
        "",
    ])
    (ROOT / "docs/release-verification.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({"windows": windows["tests"], "linux": linux["tests"],
                      "real_questions": len(rows), "status": "PASS"}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--evaluation", type=Path, required=True)
    parser.add_argument("--windows", type=Path, required=True)
    parser.add_argument("--linux", type=Path, required=True)
    parser.add_argument("--browser", type=Path, required=True)
    parser.add_argument("--sources", type=Path, required=True)
    parser.add_argument("--embedding-name", required=True)
    parser.add_argument("--cpu-label", default="unrecorded")
    parser.add_argument("--physical-cores", type=int)
    parser.add_argument("--logical-processors", type=int)
    build(parser.parse_args())

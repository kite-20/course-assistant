"""Exercise initialization and actual tool calls over the official stdio transport."""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]


async def run(course_id, document_id, output):
    parameters = StdioServerParameters(
        command=sys.executable, args=[str(ROOT / "run_mcp.py")],
        env={**os.environ, "COURSE_API_URL": "http://127.0.0.1:8766"}, cwd=str(ROOT),
    )
    report = {}
    async with stdio_client(parameters) as (read, write):
        async with ClientSession(read, write) as client:
            initialized = await client.initialize()
            report["protocol_version"] = initialized.protocolVersion
            report["tools"] = [tool.name for tool in (await client.list_tools()).tools]
            calls = [
                ("list_courses", {}),
                ("search_course", {"course_id": course_id, "question": "进程是什么？", "top_k": 5}),
                ("ask_course", {"course_id": course_id, "question": "进程是什么？"}),
                ("generate_exercises", {"course_id": course_id, "document_id": document_id,
                                        "count": 3, "request_id": "mcp-smoke-20261206"}),
            ]
            for tool, arguments in calls:
                result = await client.call_tool(tool, arguments)
                if result.isError:
                    raise ValueError(f"MCP tool failed: {tool}: {result.content}")
                report[tool] = result.model_dump(mode="json")
            invalid = await client.call_tool("search_course", {
                "course_id": "../invalid", "question": "进程是什么？", "top_k": 999,
            })
            assert invalid.isError
            report["invalid_parameters_rejected"] = True
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"protocol": report["protocol_version"], "tools": report["tools"],
                      "invalid_parameters_rejected": True}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--course", required=True)
    parser.add_argument("--document", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(run(args.course, args.document, args.output))

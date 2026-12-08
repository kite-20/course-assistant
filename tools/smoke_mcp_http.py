import argparse
import asyncio
import json
from pathlib import Path

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def run(output):
    async with streamable_http_client("http://127.0.0.1:8767/mcp") as (read, write, _):
        async with ClientSession(read, write) as client:
            initialized = await client.initialize()
            tools = await client.list_tools()
            courses = await client.call_tool("list_courses", {})
            assert not courses.isError
            report = {
                "protocol_version": initialized.protocolVersion,
                "tools": [tool.name for tool in tools.tools],
                "list_courses": courses.model_dump(mode="json"),
                "result": "PASS",
            }
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("MCP Streamable HTTP: PASS")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(run(args.output))

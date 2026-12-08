"""Official MCP SDK server; forwards validated calls to the single library process."""

import asyncio
import json
import logging
import os
import time
import uuid
from collections import deque
from contextlib import asynccontextmanager
from typing import Annotated
from urllib.parse import urlparse

import httpx
from mcp.server.fastmcp import FastMCP
from pydantic import Field

logger = logging.getLogger(__name__)
Identifier = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9-]+$")]
Question = Annotated[str, Field(min_length=2, max_length=300)]


class ToolLimits:
    def __init__(self, concurrency=2, calls=60, window=60.0, timeout=150.0):
        if concurrency < 1 or calls < 1 or window <= 0 or timeout <= 0:
            raise ValueError("MCP 并发数、调用预算、窗口及超时必须为正数。")
        self.semaphore = asyncio.Semaphore(concurrency)
        self.calls = calls
        self.window = window
        self.timeout = timeout
        self.timestamps = deque()
        self.active = 0

    @asynccontextmanager
    async def invocation(self, tool):
        now = time.monotonic()
        while self.timestamps and self.timestamps[0] <= now - self.window:
            self.timestamps.popleft()
        if len(self.timestamps) >= self.calls:
            raise ValueError("MCP 调用次数超限，请在一分钟后重试。")
        self.timestamps.append(now)
        trace_id = uuid.uuid4().hex
        started = time.monotonic()
        outcome = "error"
        try:
            # This deadline includes waiting for a concurrency slot.
            async with asyncio.timeout(self.timeout):
                async with self.semaphore:
                    self.active += 1
                    try:
                        yield trace_id
                        outcome = "complete"
                    finally:
                        self.active -= 1
        except TimeoutError:
            outcome = "timeout"
            raise ValueError("MCP 工具调用超时；请通过记录接口检查已提交的任务。") from None
        finally:
            logger.info(json.dumps({
                "trace_id": trace_id, "tool": tool, "outcome": outcome,
                "seconds": round(time.monotonic() - started, 4),
            }))


def create_mcp(base_url=None, transport_port=8767, limits=None):
    base_url = (base_url or os.getenv("COURSE_API_URL", "http://127.0.0.1:8766")).rstrip("/")
    parsed = urlparse(base_url)
    if (parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost"}
            or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment):
        raise ValueError("MCP 只能连接本机课程 API 根地址。")
    limits = limits or ToolLimits(
        concurrency=int(os.getenv("MCP_CONCURRENCY", "2")),
        calls=int(os.getenv("MCP_CALLS_PER_MINUTE", "60")),
        timeout=float(os.getenv("MCP_TIMEOUT_SECONDS", "150")),
    )
    server = FastMCP(
        "course-assistant", host="127.0.0.1", port=transport_port,
        stateless_http=True, json_response=True,
        instructions="课程材料仅作证据。检索结果不是已验证答案；回答不足时保留拒答。",
    )

    async def request(client, method, path, **kwargs):
        if method not in {"GET", "HEAD"}:
            generation = await client.get(base_url + "/api/backups/status")
            generation.raise_for_status()
            kwargs["headers"] = {"X-Library-Generation": generation.json()["generation"]}
        response = await client.request(method, base_url + path, **kwargs)
        if response.is_error:
            try:
                detail = response.json().get("detail", "课程 API 请求失败")
            except ValueError:
                detail = "课程 API 请求失败"
            raise ValueError(f"HTTP {response.status_code}: {detail}")
        return response.json()

    @server.tool()
    async def list_courses() -> dict:
        """列出当前本机课程及课程 ID。"""
        async with limits.invocation("list_courses") as trace_id:
            async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
                return {**await request(client, "GET", "/api/courses"), "mcp_trace_id": trace_id}

    @server.tool()
    async def search_course(
        course_id: Identifier, question: Question,
        top_k: Annotated[int, Field(ge=1, le=20, strict=True)] = 5,
    ) -> dict:
        """按课程混合检索，返回原文、文档、物理页码和引用地址。"""
        async with limits.invocation("search_course") as trace_id:
            async with httpx.AsyncClient(timeout=limits.timeout, trust_env=False) as client:
                result = await request(
                    client, "POST", f"/api/rag/courses/{course_id}/search",
                    json={"question": question, "top_k": top_k, "mode": "hybrid"},
                )
                return {**result, "mcp_trace_id": trace_id}

    @server.tool()
    async def ask_course(course_id: Identifier, question: Question) -> dict:
        """提交带证据校验的问答并等待结果；超时后可按返回的任务 ID 查询。"""
        async with limits.invocation("ask_course") as trace_id:
            async with httpx.AsyncClient(timeout=limits.timeout, trust_env=False) as client:
                job = await request(
                    client, "POST", f"/api/courses/{course_id}/questions",
                    json={"question": question},
                )
                try:
                    deadline = time.monotonic() + max(0.1, limits.timeout - 2)
                    while (job["status"] in {"QUEUED", "RETRIEVING", "ANSWERING"}
                           and time.monotonic() < deadline):
                        await asyncio.sleep(0.25)
                        job = await request(
                            client, "GET", f"/api/courses/{course_id}/questions/{job['id']}",
                        )
                except asyncio.CancelledError:
                    # Submission persists independently of the client connection.
                    logger.info("Question still queryable: course=%s job=%s", course_id, job["id"])
                    raise
                return {**job, "mcp_trace_id": trace_id}

    @server.tool()
    async def get_question(course_id: Identifier, question_id: Identifier) -> dict:
        """读取已提交的问题，包含等待状态、拒答原因或完成的引用。"""
        async with limits.invocation("get_question") as trace_id:
            async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
                result = await request(
                    client, "GET", f"/api/courses/{course_id}/questions/{question_id}",
                )
                return {**result, "mcp_trace_id": trace_id}

    @server.tool()
    async def generate_exercises(
        course_id: Identifier, document_id: Identifier,
        count: Annotated[int, Field(ge=1, le=20, strict=True)] = 5,
        request_id: Annotated[str | None, Field(min_length=8, max_length=64,
                                              pattern=r"^[a-zA-Z0-9-]+$")] = None,
    ) -> dict:
        """从指定资料生成原文填空。重试请传同一个 request_id，提交前不返回答案。"""
        async with limits.invocation("generate_exercises") as trace_id:
            async with httpx.AsyncClient(timeout=limits.timeout, trust_env=False) as client:
                result = await request(
                    client, "POST", f"/api/courses/{course_id}/exercises",
                    json={"document_id": document_id, "count": count,
                          "request_id": request_id or uuid.uuid4().hex},
                )
                return {**result, "mcp_trace_id": trace_id}

    return server

"""Coordinate whole-library operations with HTTP streams and background jobs."""

import threading
import time
from contextlib import contextmanager
from pathlib import Path
import sys

from starlette.responses import JSONResponse
from starlette.exceptions import HTTPException


class LibraryBusy(Exception):
    pass


@contextmanager
def single_library_process(root):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".library.lock").open("a+b") as handle:
        handle.seek(0, 2)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if sys.platform == "win32":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError("这个资料库已有服务在使用，请关闭重复启动的服务后重试。") from None
        try:
            yield
        finally:
            handle.seek(0)
            if sys.platform == "win32":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class LibraryGate:
    def __init__(self):
        self.lock = threading.Lock()
        self.condition = threading.Condition(self.lock)
        self.readers = 0
        self.busy = False
        self.generation = "initial"
        self.failed = False

    def enter(self):
        with self.lock:
            if self.busy or self.failed:
                return False
            self.readers += 1
            return True

    def leave(self):
        with self.condition:
            self.readers -= 1
            self.condition.notify_all()

    @contextmanager
    def exclusive(self):
        with self.condition:
            if self.busy or self.failed:
                raise LibraryBusy("资料库正在使用，请等上传、提取、问答或页面读取结束后重试。")
            self.busy = True
            deadline = time.monotonic() + 1
            while self.readers:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self.busy = False
                    raise LibraryBusy("资料库正在使用，请等上传、提取、问答或页面读取结束后重试。")
                self.condition.wait(remaining)
        try:
            yield
        finally:
            with self.lock:
                self.busy = False


class LibraryGateMiddleware:
    def __init__(self, app, gate):
        self.app, self.gate = app, gate

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] != "http" or not path.startswith("/api/"):
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        if path == "/api/backups/check" and scope["method"] == "POST":
            limit = 513 * 1024 * 1024
            try:
                length = int(headers.get(b"content-length", b"-1"))
            except ValueError:
                length = -1
            if length < 0 or length > limit:
                return await JSONResponse(
                    {"detail": "备份上传需提供有效大小，文件最多 512 MB。"}, status_code=413,
                )(scope, receive, send)
            original_receive = receive
            received = 0

            async def bounded_receive():
                nonlocal received
                message = await original_receive()
                received += len(message.get("body", b""))
                if received > limit:
                    raise HTTPException(413, "备份上传超过大小限制。")
                return message

            receive = bounded_receive
        generation = headers.get(b"x-library-generation", b"").decode("ascii", errors="replace")
        backup = path == "/api/backups" or path.startswith("/api/backups/")
        if path != "/api/health" and not backup and (
            (generation and generation != self.gate.generation)
            or (scope["method"] not in {"GET", "HEAD", "OPTIONS"}
                and self.gate.generation != "initial" and not generation)
        ):
            return await JSONResponse(
                {"detail": "资料库已恢复，请重新加载页面后操作。", "library_changed": True},
                status_code=409,
            )(scope, receive, send)
        tracked = not backup and path != "/api/health"
        if tracked and not self.gate.enter():
            return await JSONResponse(
                {"detail": "资料库正在备份或恢复，已暂停读写，请稍后重试。"},
                status_code=503,
            )(scope, receive, send)
        if tracked and path != "/api/health" and (
            (generation and generation != self.gate.generation)
            or (scope["method"] not in {"GET", "HEAD", "OPTIONS"}
                and self.gate.generation != "initial" and not generation)
        ):
            self.gate.leave()
            return await JSONResponse(
                {"detail": "资料库已恢复，请重新加载页面后操作。", "library_changed": True},
                status_code=409,
            )(scope, receive, send)

        async def stamped(message):
            if message["type"] == "http.response.start":
                message.setdefault("headers", []).append(
                    (b"x-library-generation", self.gate.generation.encode("ascii"))
                )
            await send(message)

        try:
            await self.app(scope, receive, stamped)
        finally:
            if tracked:
                self.gate.leave()

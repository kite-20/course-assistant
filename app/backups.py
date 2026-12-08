"""Versioned, bounded local archives and journaled whole-library replacement."""

import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import threading
import time
import uuid
import zipfile
import zlib
from contextlib import closing, contextmanager
from pathlib import Path

from .maintenance import LibraryBusy
from .storage import utc_now

FORMAT = "zhiye-library"
FORMAT_VERSION = 1
MAX_ARCHIVE = 512 * 1024 * 1024
MAX_TOTAL = 2 * 1024 * 1024 * 1024
MAX_DATABASE = 256 * 1024 * 1024
MAX_ENTRIES = 20002
TOKEN = re.compile(r"^[a-f0-9]{32}$")
DOCUMENT_ID = re.compile(r"^[A-Za-z0-9-]{1,64}$")
COMPONENTS = ("library.sqlite3", "uploads", "previews", "generation.txt")
TABLES = (
    "courses", "documents", "document_pages", "qa_jobs", "exercise_sets",
    "exercise_attempts", "review_items", "review_sessions", "review_answers", "review_meta",
)
_schema = None
_schema_lock = threading.Lock()


class BackupError(Exception):
    pass


def digest(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as source:
        while chunk := source.read(1024 * 1024):
            value.update(chunk)
    return value.hexdigest()


def write_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(".writing")
    with temporary.open("w", encoding="utf-8") as output:
        json.dump(value, output, ensure_ascii=False, indent=2)
        output.flush()
        os.fsync(output.fileno())
    os.replace(temporary, path)


def remove_component(path):
    # Only fixed names inside a checked transaction root reach this helper.
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def recover_interrupted_restore(root):
    root = Path(root).resolve()
    transaction = root / ".restore-transaction"
    if not transaction.exists():
        return
    old = transaction / "old"
    committed = transaction / "committed.json"
    if committed.exists():
        receipt = json.loads(committed.read_text(encoding="utf-8"))
        if not TOKEN.fullmatch(receipt["token"]):
            raise RuntimeError("恢复日志无效，请保留资料目录并检查，不要继续写入。")
        folder = root / "backup-staging" / receipt["token"]
        folder.mkdir(parents=True, exist_ok=True)
        write_json(folder / "result.json", receipt)
    else:
        for name in COMPONENTS:
            saved = old / name
            if saved.exists():
                remove_component(root / name)
                os.replace(saved, root / name)
    shutil.rmtree(transaction)


def schema_signature(db):
    objects = db.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"
    ).fetchall()
    signature = []
    for kind, name, table, sql in objects:
        if kind == "table" and name in TABLES:
            signature.append((kind, name, tuple(tuple(r) for r in db.execute(f'PRAGMA table_info("{name}")')),
                              tuple(tuple(r) for r in db.execute(f'PRAGMA foreign_key_list("{name}")')),
                              re.sub(r"\s+", "", sql or "").lower()))
        else:
            signature.append((kind, name, table, re.sub(r"\s+", "", sql or "").lower()))
    return signature


def expected_schema():
    global _schema
    with _schema_lock:
        if _schema is None:
            from .storage import Storage
            with tempfile.TemporaryDirectory(prefix="zhiye-schema-") as folder:
                storage = Storage(folder)
                storage.initialize()
                with storage.connect() as db:
                    _schema = schema_signature(db)
        return _schema


def check_snapshot_ids(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "source_id":
                if type(child) is not int or child < 1:
                    raise BackupError("引用来源编号无效。")
            elif key == "page_number":
                if type(child) is not int or not 1 <= child <= 1000:
                    raise BackupError("引用物理页码无效。")
            elif key == "id" or key.endswith("_id"):
                if child is not None and (not isinstance(child, str) or not DOCUMENT_ID.fullmatch(child)):
                    raise BackupError("学习记录中的编号无效。")
            check_snapshot_ids(child)
    elif isinstance(value, list):
        for child in value:
            check_snapshot_ids(child)


def inspect_database(path):
    try:
        with closing(sqlite3.connect(Path(path).as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            deadline = time.monotonic() + 20
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
            db.execute("PRAGMA trusted_schema=OFF")
            if db.execute("PRAGMA user_version").fetchone()[0] != 6:
                raise BackupError("数据库版本不兼容，本版只支持当前第 6 版资料结构。")
            if schema_signature(db) != expected_schema():
                raise BackupError("数据库结构不兼容或含不支持的表、索引、视图或触发器。")
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise BackupError("数据库完整性检查失败。")
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise BackupError("数据库记录引用不完整，不能恢复。")
            if db.execute("SELECT 1 FROM courses WHERE owner_id!='local'").fetchone():
                raise BackupError("备份含本机资料库以外的归属记录。")
            if not db.execute("SELECT 1 FROM review_meta WHERE key='existing-attempts'").fetchone():
                raise BackupError("备份缺少历史作答初始化标记，不能保证重启后记录完全一致。")
            if db.execute(
                """SELECT 1 FROM documents WHERE status IN ('QUEUED','PROCESSING')
                   OR text_status IN ('QUEUED','PROCESSING')"""
            ).fetchone() or db.execute(
                "SELECT 1 FROM qa_jobs WHERE status IN ('QUEUED','RETRIEVING','ANSWERING')"
            ).fetchone():
                raise BackupError("还有上传、文字提取或问答任务未完成。请等待结束后重新备份；本版不恢复未完成后台任务。")
            counts = {name: db.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0] for name in TABLES}
            for name in TABLES:
                identifiers = [r[1] for r in db.execute(f'PRAGMA table_info("{name}")')
                               if r[1] == "id" or r[1].endswith("_id")]
                for field in identifiers:
                    for (value,) in db.execute(f'SELECT "{field}" FROM "{name}" WHERE "{field}" IS NOT NULL'):
                        if not isinstance(value, str) or not DOCUMENT_ID.fullmatch(value):
                            raise BackupError("资料库记录编号无效，不能恢复。")
            documents = db.execute("SELECT id,size_bytes,sha256 FROM documents").fetchall()
            for document_id, size, checksum in documents:
                if (not isinstance(document_id, str) or not DOCUMENT_ID.fullmatch(document_id)
                    or type(size) is not int or not 0 < size <= 50 * 1024 * 1024
                    or not re.fullmatch(r"[a-f0-9]{64}", checksum or "")):
                    raise BackupError("资料编号、文件大小或摘要信息无效。")
            json_fields = {
                "qa_jobs": {"sources_json": list, "claims_json": list, "coverage_json": dict, "diagnostics_json": dict},
                "exercise_sets": {"questions_json": list, "diagnostics_json": dict},
                "exercise_attempts": {"answers_json": dict, "results_json": list},
                "review_items": {"question_json": dict},
                "review_sessions": {"questions_json": list, "answers_json": dict, "results_json": list},
            }
            for table, fields in json_fields.items():
                for row in db.execute(f'SELECT {",".join(fields)} FROM "{table}"'):
                    for value, kind in zip(row, fields.values()):
                        parsed = json.loads(value)
                        if not isinstance(parsed, kind):
                            raise BackupError("学习记录的内容格式无效。")
                        check_snapshot_ids(parsed)
            return counts, documents
    except (sqlite3.Error, ValueError, TypeError, RecursionError, OverflowError) as error:
        raise BackupError("备份数据库损坏或学习记录格式无效。") from error


class Backups:
    def __init__(self, storage):
        self.storage = storage
        self.folder = storage.root / "backups"
        self.staging = storage.root / "backup-staging"
        self.lock = threading.Lock()
        self.status = {"phase": "idle", "message": "尚未开始操作。"}

    @contextmanager
    def operation(self, phase, message, exclusive=False):
        if not self.lock.acquire(blocking=False):
            raise LibraryBusy("已有备份、检查或恢复正在进行，请稍后重试。")
        self.status = {"phase": phase, "message": message}
        try:
            if exclusive:
                with self.storage.gate.exclusive():
                    yield
            else:
                yield
        except Exception as error:
            self.status = {"phase": "failed", "message": str(error) if isinstance(error, (BackupError, LibraryBusy)) else "本机文件操作失败，请检查磁盘空间、文件权限后重试。"}
            if isinstance(error, sqlite3.Error):
                raise BackupError("数据库复制或检查失败，请检查磁盘空间、关闭其他占用资料库的工具后重试。") from error
            raise
        finally:
            self.lock.release()

    def idle_database(self):
        with self.storage.connect() as db:
            if db.execute(
                """SELECT (SELECT COUNT(*) FROM documents WHERE status IN ('QUEUED','PROCESSING')
                   OR text_status IN ('QUEUED','PROCESSING')) +
                   (SELECT COUNT(*) FROM qa_jobs WHERE status IN ('QUEUED','RETRIEVING','ANSWERING'))"""
            ).fetchone()[0]:
                raise BackupError("还有上传、提取或问答任务，请等任务结束后重试。")

    def export(self):
        with self.operation("backing_up", "正在生成完整备份，资料库暂时暂停读写。", exclusive=True):
            self.idle_database()
            result = self._export("manual")
            self.status = {"phase": "complete", "message": "完整备份已生成，可以下载。", **result}
            return result

    def _export(self, kind):
        self.folder.mkdir(parents=True, exist_ok=True)
        token = uuid.uuid4().hex
        name = f"zhiye-{kind}-{time.strftime('%Y%m%d-%H%M%S')}-{token}.zip"
        final = self.folder / name
        partial = self.folder / (name + ".part")
        try:
            with tempfile.TemporaryDirectory(prefix="export-", dir=self.folder) as temporary:
                snapshot = Path(temporary) / "library.sqlite3"
                with self.storage.connect() as source, closing(sqlite3.connect(snapshot)) as target:
                    deadline = time.monotonic() + 60
                    def progress(status, remaining, total):
                        if time.monotonic() > deadline:
                            raise BackupError("数据库快照超过一分钟，请关闭占用资料库的工具后重试。")
                    source.backup(target, pages=256, progress=progress)
                counts, documents = inspect_database(snapshot)
                files = {"library.sqlite3": {"size": snapshot.stat().st_size, "sha256": digest(snapshot)}}
                paths = {"library.sqlite3": snapshot}
                total = snapshot.stat().st_size
                for document_id, size, checksum in documents:
                    path = self.storage.file_path(document_id)
                    if path.is_symlink() or not path.is_file() or path.stat().st_size != size or digest(path) != checksum:
                        raise BackupError(f"原 PDF 缺失或已变化（{document_id}），无法生成完整备份。请先修复原资料。")
                    key = f"uploads/{document_id}.pdf"
                    files[key] = {"size": size, "sha256": checksum}
                    paths[key] = path
                    total += size
                if total > MAX_TOTAL or len(paths) + 1 > MAX_ENTRIES or snapshot.stat().st_size > MAX_DATABASE:
                    raise BackupError("资料库超过本版备份容量（解包后最多 2 GB，数据库最多 256 MB）。")
                if shutil.disk_usage(self.folder).free < total + 50 * 1024 * 1024:
                    raise BackupError("磁盘剩余空间不足，无法安全生成备份。")
                manifest = {"format": FORMAT, "format_version": FORMAT_VERSION, "schema_version": 6,
                            "created_at": utc_now(), "counts": counts, "files": files}
                with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
                    for key, path in paths.items():
                        archive.write(path, key)
                    archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
                if partial.stat().st_size > MAX_ARCHIVE:
                    raise BackupError("压缩后的备份超过本版 512 MB 限制，未生成完整备份。")
                with zipfile.ZipFile(partial) as archive:
                    if archive.testzip() is not None:
                        raise BackupError("备份写入校验失败，请检查磁盘后重试。")
                # Hash the actual archive members too, rather than just trusting a CRC.
                with zipfile.ZipFile(partial) as archive:
                    for key, info in files.items():
                        with archive.open(key) as source:
                            checksum = hashlib.file_digest(source, "sha256").hexdigest()
                        if checksum != info["sha256"]:
                            raise BackupError("备份期间原文件发生变化，未生成完整备份。")
                os.replace(partial, final)
                return {"filename": name, "created_at": manifest["created_at"], "counts": counts,
                        "size": final.stat().st_size, "sha256": digest(final),
                        "download_url": f"/api/backups/download/{name}"}
        except BaseException:
            partial.unlink(missing_ok=True)
            final.unlink(missing_ok=True)
            raise

    def check(self, source):
        with self.operation("checking", "正在检查备份；当前资料库不会被修改。"):
            self.staging.mkdir(parents=True, exist_ok=True)
            # Expired checks are only scratch copies; completed receipts remain for safe retries.
            for folder in self.staging.iterdir():
                if (folder.is_dir() and TOKEN.fullmatch(folder.name)
                    and not (folder / "result.json").exists()
                    and time.time() - folder.stat().st_mtime > 3600):
                    shutil.rmtree(folder)
            token = uuid.uuid4().hex
            folder = self.staging / token
            folder.mkdir()
            uploaded = folder / "input.zip"
            try:
                size = 0
                with uploaded.open("wb") as target:
                    while chunk := source.read(1024 * 1024):
                        size += len(chunk)
                        if size > MAX_ARCHIVE:
                            raise BackupError("备份文件超过 512 MB，请选择本版支持的完整备份。")
                        target.write(chunk)
                result = self.validate_archive(uploaded, folder / "validated")
                uploaded.unlink()
                result.update(token=token, checked_at=utc_now(), expires_in_seconds=3600,
                              archive_sha256=None)
                write_json(folder / "check.json", result)
                self.status = {"phase": "checked", "message": "检查通过。当前资料尚未改变，需另行确认恢复。", **result}
                return result
            except BaseException:
                shutil.rmtree(folder)
                raise

    def validate_archive(self, archive_path, destination):
        try:
            with zipfile.ZipFile(archive_path) as archive:
                entries = archive.infolist()
                if not entries or len(entries) > MAX_ENTRIES:
                    raise BackupError("备份内文件数量异常。")
                names = [entry.filename for entry in entries]
                if len(set(names)) != len(names):
                    raise BackupError("备份含重复路径，不能恢复。")
                total = 0
                for entry in entries:
                    name = entry.filename
                    valid = name in {"manifest.json", "library.sqlite3"} or re.fullmatch(
                        r"uploads/[A-Za-z0-9-]{1,64}\.pdf", name
                    )
                    mode = entry.external_attr >> 16
                    if (not valid or entry.is_dir() or entry.flag_bits & 1
                        or stat.S_ISLNK(mode) or (stat.S_IFMT(mode) not in {0, stat.S_IFREG})
                        or entry.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}):
                        raise BackupError("备份含不安全或不支持的路径、链接或压缩方式。")
                    limit = 2 * 1024 * 1024 if name == "manifest.json" else MAX_DATABASE if name == "library.sqlite3" else 50 * 1024 * 1024
                    if (entry.file_size > limit or entry.file_size < 0
                        or entry.file_size > max(entry.compress_size, 1) * 1000):
                        raise BackupError("备份内文件过大或压缩比例异常。")
                    total += entry.file_size
                if total > MAX_TOTAL:
                    raise BackupError("备份解包后超过 2 GB，不能恢复。")
                manifest = json.loads(archive.read("manifest.json"))
                if (manifest.get("format") != FORMAT or type(manifest.get("format_version")) is not int
                    or manifest["format_version"] != FORMAT_VERSION or manifest.get("schema_version") != 6):
                    raise BackupError("备份格式或版本不兼容；不支持更新版本的备份。")
                files = manifest.get("files")
                if not isinstance(files, dict) or set(names) != {"manifest.json", *files.keys()} or "library.sqlite3" not in files:
                    raise BackupError("备份文件清单不完整，存在缺少或额外的文件。")
                if not isinstance(manifest.get("created_at"), str):
                    raise BackupError("备份缺少创建时间。")
                if shutil.disk_usage(destination.parent).free < total * 2 + 50 * 1024 * 1024:
                    raise BackupError("磁盘剩余空间不足，无法安全检查及恢复备份。")
                destination.mkdir()
                (destination / "uploads").mkdir()
                for name, info in files.items():
                    entry = archive.getinfo(name)
                    if (not isinstance(info, dict) or type(info.get("size")) is not int
                        or info["size"] != entry.file_size
                        or not re.fullmatch(r"[a-f0-9]{64}", str(info.get("sha256", "")))):
                        raise BackupError("备份文件大小或摘要清单无效。")
                    target = destination / name
                    checksum = hashlib.sha256()
                    size = 0
                    with archive.open(entry) as packed, target.open("xb") as unpacked:
                        while chunk := packed.read(1024 * 1024):
                            size += len(chunk)
                            if size > info["size"]:
                                raise BackupError("实际解包大小超出清单。")
                            checksum.update(chunk)
                            unpacked.write(chunk)
                    if size != info["size"] or checksum.hexdigest() != info["sha256"]:
                        raise BackupError("备份内容完整性校验失败，文件可能损坏或已修改。")
                counts, documents = inspect_database(destination / "library.sqlite3")
                if counts != manifest.get("counts"):
                    raise BackupError("备份记录数量与数据库不一致。")
                expected = {"library.sqlite3"}
                for document_id, size, checksum in documents:
                    name = f"uploads/{document_id}.pdf"
                    expected.add(name)
                    if files.get(name) != {"size": size, "sha256": checksum}:
                        raise BackupError("备份缺少对应的原 PDF，或数据库与 PDF 不对应。")
                if expected != set(files):
                    raise BackupError("备份含不属于本资料库的额外文件。")
                write_json(destination / "manifest.json", manifest)
                return {"created_at": manifest["created_at"], "format_version": FORMAT_VERSION,
                        "counts": counts, "unpacked_size": total}
        except (zipfile.BadZipFile, zlib.error, EOFError, KeyError, ValueError, TypeError, AttributeError, RuntimeError, NotImplementedError, RecursionError, OverflowError) as error:
            raise BackupError("备份损坏或清单无效，未改变当前资料库。") from error

    def token_folder(self, token):
        if not TOKEN.fullmatch(token):
            raise BackupError("检查编号无效，请重新选择备份检查。")
        folder = self.staging / token
        if not (folder / "check.json").is_file():
            raise BackupError("未找到已检查的备份，请重新选择文件检查。")
        return folder

    def cancel(self, token):
        with self.operation("cancelling", "正在取消检查。"):
            folder = self.token_folder(token)
            if (folder / "result.json").exists():
                raise BackupError("此备份已恢复，取消不能撤销恢复。可检查并恢复保护备份。")
            shutil.rmtree(folder)
            self.status = {"phase": "idle", "message": "已取消，当前资料库没有改变。"}

    def restore(self, token, confirmed, generation):
        if confirmed is not True:
            raise BackupError("必须明确确认“替换整个资料库”，才会恢复。")
        if not TOKEN.fullmatch(token):
            raise BackupError("检查编号无效，请重新选择备份检查。")
        with self.operation("restoring", "正在保护当前资料并恢复整库，已暂停读写。", exclusive=True):
            folder = self.token_folder(token)
            receipt = folder / "result.json"
            if receipt.exists():
                result = json.loads(receipt.read_text(encoding="utf-8"))
                self.status = {"phase": "complete", "message": "此恢复已完成，没有重复替换资料库。", **result}
                return result
            if generation != self.storage.gate.generation:
                raise BackupError("当前资料库已变化，请重新检查并确认，避免覆盖另一份资料库。")
            if time.time() - (folder / "check.json").stat().st_mtime > 3600:
                raise BackupError("检查已超过一小时，请重新选择备份检查。")
            self.idle_database()
            staged = folder / "validated"
            manifest = json.loads((staged / "manifest.json").read_text(encoding="utf-8"))
            for name, info in manifest["files"].items():
                if not (staged / name).is_file() or digest(staged / name) != info["sha256"]:
                    raise BackupError("已检查的临时备份发生变化，请重新检查。")
            inspect_database(staged / "library.sqlite3")
            protection = self._export("protection")
            result = {"token": token, "restored_at": utc_now(), "counts": manifest["counts"],
                      "protection": protection, "generation": uuid.uuid4().hex}
            self.install(staged, result)
            self.storage.gate.generation = result["generation"]
            self.status = {"phase": "complete", "message": "恢复成功。旧资料已保存在保护备份中。", **result}
            return result

    def install(self, staged, result):
        root = self.storage.root
        transaction = root / ".restore-transaction"
        with self.storage.connect() as db:
            if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] != 0:
                raise BackupError("当前数据库仍被占用，已停止恢复。")
        # No connections or streams remain: sidecars can no longer change.
        for suffix in ("-wal", "-shm"):
            (Path(str(self.storage.database) + suffix)).unlink(missing_ok=True)
        transaction.mkdir()
        old = transaction / "old"
        old.mkdir()
        (staged / "previews").mkdir(exist_ok=True)
        (staged / "generation.txt").write_text(result["generation"], encoding="ascii")
        try:
            for name in COMPONENTS:
                os.replace(root / name, old / name)
                self.checkpoint(f"saved:{name}")
                os.replace(staged / name, root / name)
                self.checkpoint(f"installed:{name}")
            self.checkpoint("before_commit")
            write_json(transaction / "committed.json", result)
        except BaseException:
            try:
                recover_interrupted_restore(root)
            except BaseException:
                self.storage.gate.failed = True
                raise BackupError("恢复失败且暂时无法回退，已禁止资料库读写。请重启应用自动恢复原库，并保留保护备份。") from None
            raise BackupError("恢复中断，已回到原资料库；保护备份仍然保留。") from None
        # The commit is final. Cleanup failure must never report a rollback.
        try:
            recover_interrupted_restore(root)
        except OSError:
            pass

    def checkpoint(self, stage):
        """Fault-injection seam for isolated tests; production does nothing."""

    def download(self, name):
        if not re.fullmatch(r"zhiye-(manual|protection)-[0-9]{8}-[0-9]{6}-[a-f0-9]{32}\.zip", name):
            raise BackupError("备份文件名无效。")
        path = self.folder / name
        if not path.is_file() or path.is_symlink():
            raise BackupError("备份文件不存在，请重新生成。")
        return path

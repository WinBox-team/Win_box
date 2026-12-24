"""WinBox 离线包的生成、完整性校验与安全暂存。"""
import hashlib
import json
import re
import stat
import time
import zipfile
from pathlib import Path

from .catalog import BASELINE, managed_path
from .diagnostics import exception_chain, record
from .manifest import canonical, version_key

MAX_MANIFEST_BYTES = 8 * 1024 * 1024
MAX_FILES = 16000
MAX_TOTAL_SIZE = 4 * 1024 ** 3
EMBEDDED_MANIFEST = "offline-package.json"


def _bounded_cancel(cancel, timeout):
    """让哈希、解压和验包共享截止时间，取消不依赖不可中断的整包读取。"""
    deadline = time.monotonic() + timeout
    def check():
        if time.monotonic() >= deadline:
            raise TimeoutError("Offline package operation deadline exceeded")
        return cancel()
    return check


def _package_path(value):
    """配置只允许已知快照文件；其他路径全部复用程序资源白名单。"""
    from .archive import CONFIG_FILES, PROFILE_FILE
    if value == BASELINE or value in {"config/" + name for name in (*CONFIG_FILES, PROFILE_FILE)}:
        return value
    return managed_path(value)


def _zip_path(info):
    """不忽略未知文件或目录，避免恶意路径躲过完整包校验。"""
    if (info.is_dir() or not info.filename.startswith("WinBox/")
            or stat.S_ISLNK(info.external_attr >> 16) or info.flag_bits & 1):
        raise ValueError("Unsafe offline ZIP entry: " + info.filename)
    relative = info.filename[7:]
    if relative == EMBEDDED_MANIFEST:
        return relative
    return _package_path(relative)


def _hash_stream(stream, cancel=lambda: False, progress=lambda *_: None, maximum=MAX_TOTAL_SIZE):
    digest = hashlib.sha256()
    size = 0
    while True:
        if cancel():
            raise InterruptedError("Offline package operation cancelled")
        block = stream.read(1024 * 1024)
        if not block:
            break
        digest.update(block)
        size += len(block)
        if size > maximum:
            raise ValueError("Offline package entry exceeds its declared size")
        progress(size)
    return size, digest.hexdigest()


def export_offline_package(root, catalog, desktop, progress=lambda *_: None,
                           cancel=lambda: False, timeout=600):
    """生成单个自带校验清单的离线 ZIP；失败时清理本次压缩包。"""
    from .archive import create_desktop_archive
    cancel = _bounded_cancel(cancel, timeout)
    archive_path = None
    record("offline_export_started", mode="export", version=catalog.get("version", ""),
           file_count=len(catalog.get("files", [])))
    try:
        archive_path = create_desktop_archive(root, catalog, desktop, progress, cancel, timeout)
        entries = []
        total = 0
        with zipfile.ZipFile(archive_path) as archive:
            for info in archive.infolist():
                path = _zip_path(info)
                if len(entries) >= MAX_FILES - 1:
                    raise ValueError("Offline package has too many files")
                with archive.open(info) as stream:
                    size, digest = _hash_stream(stream, cancel, maximum=info.file_size)
                if size != info.file_size:
                    raise ValueError("Offline package entry size mismatch: " + path)
                total += size
                if total > MAX_TOTAL_SIZE:
                    raise ValueError("Offline package exceeds the size limit")
                entries.append({"path": path, "size": size, "sha256": digest})
        if not entries:
            raise ValueError("Offline package contains no installable WinBox files")
        payload = {
            "schema": 1, "product": "WinBox", "platform": "win-x64",
            "version": catalog["version"], "archive_name": archive_path.name,
            "resource_revision": catalog.get("resource_revision", 0),
            "files": sorted(entries, key=lambda item: item["path"].casefold()),
        }
        payload["manifest_sha256"] = hashlib.sha256(canonical(payload)).hexdigest()
        data = canonical(payload)
        if len(data) > MAX_MANIFEST_BYTES:
            raise ValueError("Offline verification file exceeds the size limit")
        with zipfile.ZipFile(archive_path, "a", compression=zipfile.ZIP_DEFLATED, compresslevel=3) as package:
            package.writestr("WinBox/" + EMBEDDED_MANIFEST, data)
        # The source archive was already fully read by create_desktop_archive;
        # verify only the new entry here instead of synchronously rereading gigabytes.
        with zipfile.ZipFile(archive_path) as package:
            embedded = package.read("WinBox/" + EMBEDDED_MANIFEST)
            if embedded != data:
                raise ValueError("离线包内置校验文件写入失败。")
        record("offline_export_completed", mode="export", version=catalog.get("version", ""),
               archive_name=archive_path.name, archive_size=archive_path.stat().st_size,
               file_count=len(entries))
        return archive_path
    except InterruptedError:
        record("offline_export_cancelled", mode="export", version=catalog.get("version", ""), cancelled=True)
        if archive_path is not None:
            archive_path.unlink(missing_ok=True)
        raise
    except BaseException as exc:
        record("offline_export_failed", mode="export", version=catalog.get("version", ""),
               error_type=type(exc).__name__, chain=exception_chain(exc))
        if archive_path is not None:
            archive_path.unlink(missing_ok=True)
        raise


def _verify_offline_package(archive_path, manifest_path=None, cancel=lambda: False,
                            progress=lambda *_: None, timeout=600):
    """验证 ZIP 内置清单、压缩完整性、路径和所有可安装文件的 SHA-256。"""
    archive_path = Path(archive_path).resolve()
    cancel = _bounded_cancel(cancel, timeout)
    if not archive_path.is_file():
        raise FileNotFoundError("离线包 ZIP 不存在，请重新选择可信来源的完整离线包。")
    external_manifest = Path(manifest_path).resolve() if manifest_path is not None else None
    if external_manifest is not None and (not external_manifest.is_file() or external_manifest.stat().st_size > MAX_MANIFEST_BYTES):
        raise FileNotFoundError("离线包外置校验文件缺失或超过大小限制。")
    with zipfile.ZipFile(archive_path) as package:
        embedded = [info for info in package.infolist() if info.filename == "WinBox/" + EMBEDDED_MANIFEST]
        if external_manifest is None and not embedded:
            legacy_manifest = archive_path.with_suffix(".winbox.json")
            if legacy_manifest.is_file() and legacy_manifest.stat().st_size <= MAX_MANIFEST_BYTES:
                external_manifest = legacy_manifest.resolve()
        if external_manifest is None:
            if len(embedded) != 1 or embedded[0].file_size > MAX_MANIFEST_BYTES:
                raise ValueError("ZIP 内缺少唯一且有效的离线校验清单。请重新导出离线包。")
            payload = json.loads(package.read(embedded[0]).decode("utf-8"))
        else:
            payload = json.loads(external_manifest.read_text(encoding="utf-8"))
    manifest_source = "external" if external_manifest is not None else "embedded"
    if (not isinstance(payload, dict) or payload.get("schema") != 1
            or payload.get("product") != "WinBox" or payload.get("platform") != "win-x64"):
        raise ValueError("离线包校验文件的产品或平台不匹配。")
    manifest_sha = payload.pop("manifest_sha256", None)
    if not isinstance(manifest_sha, str) or hashlib.sha256(canonical(payload)).hexdigest() != manifest_sha:
        raise ValueError("离线校验清单自身的 SHA-256 校验失败。")
    if not isinstance(payload.get("version"), str):
        raise ValueError("离线包版本无效。")
    version_key(payload.get("version"))
    if payload.get("archive_name") != archive_path.name:
        raise ValueError("离线包与校验文件的文件名不匹配。")
    archive_sha = None
    if external_manifest is not None:
        if type(payload.get("archive_size")) is not int or not 1 <= payload["archive_size"] <= MAX_TOTAL_SIZE:
            raise ValueError("离线 ZIP 大小字段无效。")
        if archive_path.stat().st_size != payload["archive_size"]:
            raise ValueError("离线 ZIP 的大小或 SHA-256 校验失败。")
        with archive_path.open("rb") as stream:
            archive_size, archive_sha = _hash_stream(stream, cancel, lambda done: progress(done, payload["archive_size"], "正在校验 ZIP"))
        if archive_size != payload.get("archive_size") or archive_sha != payload.get("archive_sha256"):
            raise ValueError("离线 ZIP 的大小或 SHA-256 校验失败。")
    expected = payload.get("files")
    if not isinstance(expected, list) or not 1 <= len(expected) <= MAX_FILES:
        raise ValueError("离线包文件清单无效。")
    by_path = {}
    total = 0
    for item in expected:
        if not isinstance(item, dict):
            raise ValueError("离线文件条目无效。")
        path = _package_path(item.get("path"))
        if path.casefold() in by_path:
            raise ValueError("离线包清单包含重复路径：" + path)
        size = item.get("size")
        digest = item.get("sha256")
        if type(size) is not int or not 0 <= size <= MAX_TOTAL_SIZE or not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("离线包文件清单字段无效：" + path)
        total += size
        if total > MAX_TOTAL_SIZE:
            raise ValueError("离线包超过总大小限制。")
        by_path[path.casefold()] = {"path": path, "size": size, "sha256": digest}
    if external_manifest is not None and (not isinstance(payload.get("archive_sha256"), str)
            or not re.fullmatch(r"[a-f0-9]{64}", payload["archive_sha256"])):
        raise ValueError("离线 ZIP 指纹格式无效。")
    revision = payload.get("resource_revision", 0)
    if type(revision) is not int or revision < 0:
        raise ValueError("离线包资源批次无效。")
    files = []
    baseline = None
    completed = 0
    with zipfile.ZipFile(archive_path) as archive:
        if len(archive.infolist()) > MAX_FILES:
            raise ValueError("离线 ZIP 文件数量超过限制。")
        seen = set()
        for info in archive.infolist():
            path = _zip_path(info)
            if path == EMBEDDED_MANIFEST:
                if external_manifest is not None:
                    raise ValueError("离线 ZIP 内外同时存在校验清单，请重新导出。")
                continue
            item = by_path.get(path.casefold())
            if item is None or path.casefold() in seen:
                raise ValueError("离线 ZIP 与文件清单不一致：" + path)
            if info.file_size != item["size"]:
                raise ValueError("离线 ZIP 条目大小不匹配：" + path)
            with archive.open(info) as stream:
                size, digest = _hash_stream(stream, cancel, lambda done: progress(completed + done, total, "checking_files"), maximum=item["size"])
            if size != item["size"] or digest != item["sha256"]:
                raise ValueError("离线文件指纹校验失败：" + path)
            seen.add(path.casefold())
            completed += size
            if path == BASELINE:
                if size > MAX_MANIFEST_BYTES:
                    raise ValueError("离线基线超过大小限制。")
                baseline = json.loads(archive.read(info))
            elif not path.startswith("config/"):
                files.append(item)
    if seen != set(by_path):
        missing = sorted(set(by_path) - seen)
        raise ValueError("离线 ZIP 缺少清单文件：" + by_path[missing[0]]["path"])
    if (not isinstance(baseline, dict) or baseline.get("version") != payload["version"]
            or baseline.get("resource_revision", 0) != revision
            or not isinstance(baseline.get("files"), list)):
        raise ValueError("离线基线与校验清单不一致。")
    official = set()
    for item in baseline["files"]:
        if not isinstance(item, dict):
            raise ValueError("离线基线文件条目无效。")
        path = managed_path(item.get("path"))
        expected_item = by_path.get(path.casefold())
        if path.casefold() in official or not expected_item or any(item.get(key) != expected_item[key] for key in ("size", "sha256")):
            raise ValueError("离线基线文件指纹不一致：" + path)
        official.add(path.casefold())
    if "winbox.exe" not in official:
        raise ValueError("离线包缺少 WinBox 主程序。")
    catalog_files = [dict(item, blob_sha256=item["sha256"], blob_size=item["size"]) for item in files]
    if archive_sha is None:
        with archive_path.open("rb") as stream:
            _, archive_sha = _hash_stream(
                stream, cancel,
                lambda done: progress(done, archive_path.stat().st_size, "checking_zip"),
            )
    return {"version": payload["version"], "resource_revision": revision,
            "files": catalog_files, "retired": [], "migrations": [], "history": [],
            "archive_sha256": archive_sha,
            "official_paths": sorted(official), "manifest_source": manifest_source}


def verify_offline_package(archive_path, manifest_path=None, cancel=lambda: False,
                           progress=lambda *_: None, timeout=600):
    """带诊断记录地验证离线 ZIP；不记录本机完整路径，只记录文件名和摘要。"""
    archive_path = Path(archive_path).resolve()
    archive_name = archive_path.name
    archive_size = archive_path.stat().st_size if archive_path.is_file() else None
    record("offline_import_started", mode="import", archive_name=archive_name,
           archive_size=archive_size, manifest_source="external" if manifest_path else "embedded")
    try:
        result = _verify_offline_package(archive_path, manifest_path, cancel, progress, timeout)
    except InterruptedError:
        record("offline_import_cancelled", mode="import", archive_name=archive_name, cancelled=True)
        raise
    except BaseException as exc:
        record("offline_import_failed", mode="import", archive_name=archive_name,
               error_type=type(exc).__name__, chain=exception_chain(exc))
        raise
    record("offline_import_verified", mode="import", version=result["version"],
           archive_name=archive_name, archive_size=archive_size,
           archive_sha256=result.get("archive_sha256"), file_count=len(result["files"]),
           manifest_source=result.get("manifest_source"))
    result["archive_name"] = archive_name
    result["archive_size"] = archive_size
    return result


def stage_offline_package(root, stage, archive_path, manifest_path=None, progress=lambda *_: None,
                          cancel=lambda: False):
    """再次验包并将文件解到受限更新暂存区，供独立更新器事务替换。"""
    from .planner import sha256_file
    cancel = _bounded_cancel(cancel, 600)
    root = Path(root).resolve(); stage = Path(stage)
    staging_root = root / ".winbox-update"
    if (stage.parent.resolve() != staging_root or stage.is_symlink()
            or staging_root.is_symlink() or (staging_root.exists() and getattr(staging_root.stat(), "st_file_attributes", 0) & 0x400)):
        raise ValueError("离线更新暂存目录无效。")
    stage = staging_root / stage.name
    catalog = verify_offline_package(
        archive_path, manifest_path, cancel,
        lambda done, total, phase: progress(phase, done, total),
    )
    installed_baseline = root / BASELINE
    if installed_baseline.is_file():
        current = json.loads(installed_baseline.read_text(encoding="utf-8"))
        if version_key(catalog["version"]) < version_key(current.get("version", "0.0")):
            raise ValueError("离线包版本低于当前 WinBox，已停止降级安装。")
    stage.mkdir(parents=True, exist_ok=True)
    by_name = {item["path"].casefold(): item for item in catalog["files"]}
    total_bytes = sum(item["size"] for item in catalog["files"])
    staged_bytes = 0
    with zipfile.ZipFile(archive_path) as archive:
        for info in archive.infolist():
            if info.is_dir() or not info.filename.startswith("WinBox/"):
                continue
            relative = info.filename[7:]
            try:
                item = by_name[managed_path(relative).casefold()]
            except ValueError:
                continue
            except KeyError:
                continue
            target = stage / (item["sha256"] + ".file")
            if target.is_symlink():
                raise ValueError("Linked offline staging file")
            if target.is_file() and target.stat().st_size == item["size"] and sha256_file(target, cancel) == item["sha256"]:
                staged_bytes += item["size"]
                progress("staging", staged_bytes, total_bytes)
                continue
            digest = hashlib.sha256()
            with archive.open(info) as source, target.open("wb") as output:
                received = 0
                while True:
                    if cancel():
                        raise InterruptedError("Offline package import cancelled")
                    block = source.read(1024 * 1024)
                    if not block:
                        break
                    received += len(block)
                    if received > item["size"]:
                        raise ValueError("Offline staging size exceeded")
                    output.write(block); digest.update(block)
                    progress("staging", staged_bytes + received, total_bytes)
            if target.stat().st_size != item["size"] or digest.hexdigest() != item["sha256"]:
                target.unlink(missing_ok=True)
                raise ValueError("离线暂存文件校验失败：" + item["path"])
            staged_bytes += item["size"]
    return catalog


def cleanup_offline_stage(stage, catalog=None):
    """清理已完成的离线事务；成功事务连同备份和元数据一起移除。"""
    stage = Path(stage)
    if stage.is_symlink() or not re.fullmatch(r"[a-f0-9]{64}", stage.name):
        raise ValueError("Invalid offline staging directory")
    journal_path = stage / "journal.json"
    if journal_path.is_symlink() or not journal_path.is_file():
        raise ValueError("Offline transaction journal is missing")
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    state = journal.get("state")
    if state not in {"complete", "rolled_back"}:
        return False
    # 回滚目录是恢复证据；即使事务已结束也不清除备份或诊断元数据。
    if state == "rolled_back":
        record("offline_cleanup_deferred", mode="import", source="offline", stage="cleanup",
               cleanup_pending=True, error="rollback_evidence_retained")
        return False
    record("offline_cleanup_started", mode="import", source="offline", stage="cleanup")

    # 暂存文件名是内容 SHA-256；只接受这个固定格式，未知文件不递归删除。
    paths = []
    for path in stage.iterdir():
        if path.name in {"WinBoxUpdater.exe", "WinBoxUpdateWorker.exe"} or re.fullmatch(r"[a-f0-9]{64}\.file", path.name):
            paths.append(path)
        elif path.name not in {"backup", "journal.json", "job.json", "progress.json", "result.json",
                              "official-config-merge.json", "ui-process.json", "ui.log", "use.lock", "retirement.json"}:
            record("offline_cleanup_deferred", mode="import", source="offline", stage="cleanup",
                   error="unknown_staging_file", cleanup_pending=True)
            return False
    backup = stage / "backup"
    if backup.exists() and (backup.is_symlink() or not backup.is_dir()):
        raise ValueError("Linked offline backup directory")
    if backup.is_dir():
        entries = journal.get("entries", [])
        if not isinstance(entries, list):
            raise ValueError("Invalid offline transaction journal")
        expected = {str(index) for index in range(len(entries))}
        actual = set()
        for path in backup.iterdir():
            if path.is_symlink() or not re.fullmatch(r"\d+", path.name):
                record("offline_cleanup_deferred", mode="import", source="offline", stage="cleanup",
                       error="unknown_backup_file", cleanup_pending=True)
                return False
            actual.add(path.name)
            if path.name not in expected:
                record("offline_cleanup_deferred", mode="import", source="offline", stage="cleanup",
                       error="unexpected_backup_index", cleanup_pending=True)
                return False
        paths.extend(backup / name for name in sorted(actual))

    removed = 0
    removed_bytes = 0
    failed = 0
    for path in paths:
        if path.is_symlink():
            raise ValueError("Linked offline staging file")
        try:
            try:
                size = path.stat().st_size
            except FileNotFoundError:
                size = 0
            path.unlink(missing_ok=True)
            removed += 1
            removed_bytes += size
        except OSError:
            failed += 1
    if failed:
        record("offline_cleanup_deferred", mode="import", source="offline", stage="cleanup",
               cleanup_removed_count=removed, cleanup_failed_count=failed,
               cleanup_bytes=removed_bytes, cleanup_pending=True)
        return False
    if backup.is_dir():
        try:
            backup.rmdir()
        except OSError:
            record("offline_cleanup_deferred", mode="import", source="offline", stage="cleanup",
                   cleanup_removed_count=removed, cleanup_failed_count=1,
                   cleanup_bytes=removed_bytes, cleanup_pending=True)
            return False

    metadata = ("journal.json", "job.json", "progress.json", "result.json",
                "official-config-merge.json", "ui-process.json", "ui.log", "use.lock", "retirement.json")
    for name in metadata:
        path = stage / name
        if not path.exists():
            continue
        try:
            try:
                size = path.stat().st_size
            except FileNotFoundError:
                size = 0
            path.unlink()
            removed += 1
            removed_bytes += size
        except OSError:
            failed += 1
    if failed:
        record("offline_cleanup_deferred", mode="import", source="offline", stage="cleanup",
               cleanup_removed_count=removed, cleanup_failed_count=failed,
               cleanup_bytes=removed_bytes, cleanup_pending=True)
        return False
    try:
        stage.rmdir()
    except OSError:
        record("offline_cleanup_deferred", mode="import", source="offline", stage="cleanup",
               cleanup_removed_count=removed, cleanup_failed_count=1,
               cleanup_bytes=removed_bytes, cleanup_pending=True)
        return False
    record("offline_cleanup_completed", mode="import", source="offline", stage="cleanup",
           cleanup_removed_count=removed, cleanup_failed_count=0,
           cleanup_bytes=removed_bytes, cleanup_pending=False)
    return True

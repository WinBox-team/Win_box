"""\u53ef\u53d6\u6d88\u7684\u540e\u53f0\u6587\u4ef6\u8ba1\u5212\u548c\u589e\u91cf\u4e0b\u8f7d\u3002"""
import hashlib
import json
import shutil
import threading
import time
import zlib
from pathlib import Path
from .diagnostics import record, begin_operation, exception_chain, endpoint_host, route_identity
from urllib.parse import urlsplit
from PySide6.QtCore import QThread, Signal
from .planner import make_plan, preview_plan, sha256_file
from .manifest import canonical


def _content_range_start(value, expected_total):
    """读取并验证续传响应的 Content-Range 起点与总长度。"""
    import re
    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", value or "")
    if not match:
        raise ValueError("Update server returned an invalid Content-Range")
    start, end, total = map(int, match.groups())
    if start > end or total != expected_total or end != total - 1:
        raise ValueError("Update server returned an inconsistent Content-Range")
    return start


def _download_blob(session, bridges, channel, base, entry, part, cancel, progress):
    """按现存 .part 长度继续下载；服务器忽略 Range 时安全地重开文件。"""
    import requests
    proxy_url = bridges.http_proxy(channel.proxy_url)
    proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else {}
    expected = entry["blob_size"]
    received = part.stat().st_size if part.is_file() else 0
    if received > expected:
        part.unlink(missing_ok=True)
        received = 0
    headers = {"Accept-Encoding": "identity"}
    if received:
        headers["Range"] = f"bytes={received}-"
    if cancel():
        raise InterruptedError("Update cancelled")
    started = time.monotonic()
    with session.get(base + "/blobs/" + entry["blob_sha256"] + ".z", proxies=proxies,
                     headers=headers, timeout=(5, 5), stream=True, allow_redirects=False) as response:
        if response.headers.get("Content-Encoding", "identity").lower() != "identity":
            raise ValueError("Update server changed the byte representation")
        if received and response.status_code == 206:
            start = _content_range_start(response.headers.get("Content-Range"), expected)
            if start != received:
                raise ValueError("Update server resumed from the wrong byte offset")
            mode = "ab"
        elif response.status_code == 200:
            # A server that ignores Range has returned the full body; never append it.
            received = 0
            mode = "wb"
        else:
            raise ValueError("Update download HTTP " + str(response.status_code))
        with part.open(mode) as stream:
            for block in response.iter_content(65536):
                if cancel():
                    raise InterruptedError("Update cancelled")
                if time.monotonic() - started > 300:
                    raise ValueError("File download deadline exceeded")
                if not block:
                    continue
                received += len(block)
                if received > expected:
                    raise ValueError("Download exceeds signed size")
                stream.write(block)
                progress(received)
    if part.stat().st_size != expected:
        raise requests.ConnectionError("Update download ended before the signed size")


def unpack_blob(source,target,entry,cancel=lambda:False):
    """\u9650\u5b9a\u89e3\u538b\u8f93\u51fa\uff0c\u540c\u65f6\u6821\u9a8c\u538b\u7f29\u5185\u5bb9\u548c\u539f\u6587\u4ef6\u6307\u7eb9\u3002"""
    if source.stat().st_size!=entry["blob_size"] or sha256_file(source,cancel)!=entry["blob_sha256"]:
        raise ValueError("Downloaded object fingerprint mismatch")
    unpacker=zlib.decompressobj(); digest=hashlib.sha256(); size=0
    temporary=target.with_suffix(".part")
    try:
        with source.open("rb") as inp,temporary.open("wb") as out:
            while True:
                block=inp.read(65536)
                if not block: break
                while block:
                    if cancel(): raise InterruptedError("Update cancelled")
                    data=unpacker.decompress(block,min(1024*1024,entry["size"]-size+1))
                    size+=len(data)
                    if size>entry["size"]: raise ValueError("Decompressed file exceeds signed size")
                    digest.update(data); out.write(data)
                    block=unpacker.unconsumed_tail
            if not unpacker.eof or unpacker.unused_data or size!=entry["size"] or digest.hexdigest()!=entry["sha256"]:
                raise ValueError("Decompressed file fingerprint mismatch")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


class UpdateTransfer(QThread):
    """\u540c\u4e00\u65f6\u523b\u53ea\u8fd0\u884c\u4e00\u9879\u8ba1\u5212\u6216\u4e0b\u8f7d\uff0c\u9875\u9762\u53ea\u8ba2\u9605\u7ed3\u679c\u3002"""
    result=Signal(object)
    failed=Signal(str)
    progress=Signal(int,int,str)
    preview=Signal(object)

    def __init__(self,root,catalog,manifest,download=False,parent=None,channels=None,cache=None):
        super().__init__(parent)
        self.root=Path(root); self.catalog=catalog; self.manifest=manifest; self.download=download
        self.cancel_event=threading.Event(); self.channels=channels
        self._last_progress=0
        self.cache=cache

    def cancel(self):
        self.cancel_event.set()

    def run(self):
        begin_operation('download' if self.download else 'plan',self.catalog.get('version',''))
        record('transfer_started',stage='download' if self.download else 'plan')
        try:
            if not self.download: self.preview.emit(preview_plan(self.root,self.catalog))
            plan=make_plan(self.root,self.catalog,self.cancel_event.is_set,cache=self.cache)
            record('plan_completed',conflict_count=len(plan['conflicts']),removed_count=len(plan['removed']),conflicts=json.dumps(plan['conflicts'][:16],ensure_ascii=True))
            if self.download:
                self.preview.emit(plan)
                if plan["conflicts"]: raise ValueError("Local edited files conflict; review the update plan first")
                self._download(plan)
            if not self.cancel_event.is_set(): self.result.emit(plan)
        except InterruptedError:
            pass
        except Exception as exc:
            record('transfer_failed',error_type=type(exc).__name__,chain=exception_chain(exc))
            if not self.cancel_event.is_set(): self.failed.emit(str(exc))

    def _download(self,plan):
        from .cache import prune_completed
        prune_completed(self.root)
        import requests
        from modules.http_socks_bridge import ProxyBridgePool
        from modules.network_policy import allowed_channels
        from .manifest import verify_manifest
        release=verify_manifest(self.manifest,__import__("modules.app_update_services.trust",fromlist=["PUBLIC_KEY"]).PUBLIC_KEY)
        base=release.catalog_url.split("/catalog/")[0]
        stage=self.root/".winbox-update"/release.catalog_sha256
        stage.mkdir(parents=True,exist_ok=True)
        if stage.is_symlink() or not stage.resolve().is_relative_to(self.root.resolve()): raise ValueError("Unsafe staging directory")
        from modules.platform_services.app_update_runtime import prune_runtimes
        prune_runtimes(stage)
        required=sum(item["size"]+item["blob_size"] for item in plan["files"])
        if shutil.disk_usage(self.root).free<required*2+128*1024*1024: raise ValueError("Not enough disk space for download and rollback")
        channels=self.channels
        if channels is None:
            config=json.loads((self.root/"config/app_update.json").read_text(encoding="utf-8")); mode=config.get("network_mode","auto")
            channels=allowed_channels(None,"direct" if mode=="direct" else "proxy")
            if not channels and mode=="auto": channels=allowed_channels(None,"direct")
        if not channels: raise ValueError("No update network route")
        done=0; total=plan["download_bytes"]
        with requests.Session() as session, ProxyBridgePool() as bridges:
            session.trust_env=False
            for entry in plan["files"]:
                if self.cancel_event.is_set(): raise InterruptedError()
                target=stage/(entry["sha256"]+".file")
                if target.is_file() and target.stat().st_size==entry["size"] and sha256_file(target,self.cancel_event.is_set)==entry["sha256"]:
                    done+=entry["blob_size"]; self.progress.emit(done,total,entry["path"]); continue
                compressed=stage/(entry["blob_sha256"]+".z")
                if not (compressed.is_file() and compressed.stat().st_size==entry["blob_size"] and sha256_file(compressed,self.cancel_event.is_set)==entry["blob_sha256"]):
                    part=compressed.with_suffix(".part")
                    if (part.is_file() and part.stat().st_size==entry["blob_size"]
                            and sha256_file(part,self.cancel_event.is_set)==entry["blob_sha256"]):
                        part.replace(compressed)
                if not (compressed.is_file() and compressed.stat().st_size==entry["blob_size"] and sha256_file(compressed,self.cancel_event.is_set)==entry["blob_sha256"]):
                    last=None
                    last_progress=time.monotonic()
                    def emit_progress(received):
                        nonlocal last_progress
                        now=time.monotonic()
                        if now-last_progress>=0.1 or received==entry["blob_size"]:
                            last_progress=now
                            self.progress.emit(done+received,total,entry["path"])
                    for channel in channels:
                        part=compressed.with_suffix(".part")
                        record('download_request',host=endpoint_host(base),route=channel.name,route_id=route_identity(channel.proxy_url),blob=entry['blob_sha256'],expected=entry['blob_size'])
                        try:
                            _download_blob(
                                session, bridges, channel, base, entry, part,
                                self.cancel_event.is_set,
                                emit_progress,
                            )
                            part.replace(compressed); last=None; break
                        except requests.exceptions.SSLError: raise
                        except requests.RequestException as exc:
                            received=part.stat().st_size if part.is_file() else 0
                            record('download_route_failed',route=channel.name,received=received,error_type=type(exc).__name__,chain=exception_chain(exc))
                            last=exc
                        except ValueError as exc:
                            # Invalid range metadata or a bad response cannot be appended later.
                            part.unlink(missing_ok=True)
                            last=exc
                    if last is not None: raise last
                    if not compressed.is_file():
                        raise ValueError("Update blob was not finalized")
                    if compressed.stat().st_size != entry["blob_size"] or sha256_file(compressed,self.cancel_event.is_set)!=entry["blob_sha256"]:
                        compressed.unlink(missing_ok=True)
                        raise ValueError("Resumed update download fingerprint mismatch")
                unpack_blob(compressed,target,entry,self.cancel_event.is_set)
                compressed.unlink(missing_ok=True)
                done+=entry["blob_size"]; self.progress.emit(done,total,entry["path"])
        (stage/"manifest.json").write_bytes(self.manifest)
        (stage/"catalog.json").write_bytes(canonical(self.catalog))
        import sys
        if getattr(sys,'frozen',False):
            from modules.platform_services.app_update_install import prepare_helper
            prepare_helper(self.root,stage)
        plan["stage"]=str(stage)

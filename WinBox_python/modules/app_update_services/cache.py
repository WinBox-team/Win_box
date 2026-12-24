"""\u4ec5\u56de\u6536\u5df2\u9a8c\u7b7e\u3001\u5df2\u5b8c\u6210\u4e8b\u52a1\u7684\u4e34\u65f6\u8d44\u6e90\u3002"""
import json
import re
from pathlib import Path
from .catalog import parse_catalog
from .manifest import verify_manifest
from .trust import PUBLIC_KEY


def cleanup_stage(stage,remove_metadata=False):
    """\u4e0d\u9012\u5f52\u5220\u9664\u672a\u77e5\u5185\u5bb9\uff0c\u53ea\u6e05\u9664\u6e05\u5355\u786e\u8ba4\u7684\u4e34\u65f6\u6587\u4ef6\u3002"""
    stage=Path(stage)
    if stage.is_symlink() or not re.fullmatch("[a-f0-9]{64}",stage.name):raise ValueError("Invalid cache location")
    journal=json.loads((stage/"journal.json").read_text(encoding="utf-8"))
    if journal["state"] not in {"complete","rolled_back"}:return False
    from .update_origin import is_offline_stage
    if is_offline_stage(stage,journal):
        # 重启后回收之前仍被占用的安装器；离线备份继续保留，不走在线验签。
        from .offline_package import cleanup_offline_stage
        return cleanup_offline_stage(stage,None)
    release=verify_manifest((stage/"manifest.json").read_bytes(),PUBLIC_KEY)
    if release.catalog_sha256!=stage.name:raise ValueError("Cache identity mismatch")
    catalog=parse_catalog((stage/"catalog.json").read_bytes(),release)
    from modules.platform_services.app_update_runtime import cleanup_runtime
    pending=not cleanup_runtime(stage)
    paths=[stage/"WinBoxUpdater.exe",stage/"WinBoxUpdateWorker.exe"]
    for item in catalog["files"]:paths.extend([stage/(item["sha256"]+".file"),stage/(item["blob_sha256"]+".z")])
    backup=stage/"backup"
    if backup.is_symlink():raise ValueError("Linked backup cache")
    paths.extend(backup/str(index) for index in range(len(journal["entries"])))
    for path in paths:
        if path.is_symlink():raise ValueError("Linked cache file")
        try:path.unlink(missing_ok=True)
        except OSError:pending=True
    if backup.is_dir():
        try:backup.rmdir()
        except OSError:pending=True
    if remove_metadata and not pending:
        merge_journal=stage/"official-config-merge.json"
        if merge_journal.exists():
            if merge_journal.is_symlink() or merge_journal.stat().st_size>12_000_000: raise ValueError("Invalid configuration merge journal")
            merge_state=json.loads(merge_journal.read_text(encoding="utf-8")).get("state")
            if merge_state!="complete": return False
            try: merge_journal.unlink()
            except OSError: pending=True
        for name in ("WinBoxUpdater.exe","WinBoxUpdateWorker.exe","job.json","progress.json","result.json","ui-process.json","ui.log","use.lock","retirement.json"):
            try:(stage/name).unlink(missing_ok=True)
            except OSError:pending=True
        if not pending:
            for name in ("journal.json","catalog.json","manifest.json"):(stage/name).unlink(missing_ok=True)
            try:stage.rmdir()
            except OSError:pending=True
    return not pending


def prune_completed(root,cancel=lambda:False):
    """Keep the most recent completed update record; retain rollback records."""
    cache=Path(root)/".winbox-update"
    if not cache.is_dir() or (cache/"active.json").exists():return
    from modules.platform_services.app_update_maintenance import installation_lock
    with installation_lock(root):
        folders=[]
        for stage in cache.iterdir():
            if cancel():return
            if stage.is_dir() and not stage.is_symlink() and re.fullmatch("[a-f0-9]{64}",stage.name) and (stage/"journal.json").is_file():
                state=json.loads((stage/"journal.json").read_text(encoding="utf-8")).get("state")
                if state in {"complete","rolled_back"}:folders.append((stage,state))
        completed_seen = False
        for stage,state in sorted(folders,key=lambda pair:pair[0].stat().st_mtime,reverse=True):
            if cancel():return
            remove_metadata = state == "complete" and completed_seen
            if state == "complete": completed_seen = True
            cleanup_stage(stage,remove_metadata=remove_metadata)

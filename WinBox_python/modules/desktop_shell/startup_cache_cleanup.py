"""进程启动的一次性缓存维护，不保存或标准化用户配置。"""

import os
import tempfile
from pathlib import Path


def cleanup_startup_caches(cancel, warn, update_root):
    """仅维护 WinBox 自有更新缓存；不再访问独立工具及遗留字典工作区。"""
    from modules.config_manager import BASE_DIR
    from modules.app_update_services.diagnostics import begin_operation, record, exception_chain, persist_operation
    begin_operation("startup_maintenance")
    record("offline_cleanup_scan_started", mode="import", source="offline", stage="cleanup")
    try:
        from modules.update_services.update_workspace import cleanup_stale_update_workspaces
        cleanup_stale_update_workspaces(update_root, cancel, warn=warn)
        # 维护线程传入取消事件；下游更新服务接收返回布尔值的检查函数。
        is_cancelled = cancel.is_set
        if is_cancelled():
            record("offline_cleanup_deferred", mode="import", source="offline", stage="cleanup",
                   cleanup_pending=True, error="maintenance_cancelled")
            return
        from modules.app_update_services.cache import prune_completed
        from modules.app_update_services.retirement import cleanup_retired
        cleanup_retired(BASE_DIR,cancel=is_cancelled)
        prune_completed(BASE_DIR,cancel=is_cancelled)
        record("offline_cleanup_scan_completed", mode="import", source="offline", stage="cleanup",
               cleanup_pending=False)
    except Exception as exc:
        record("offline_cleanup_failed", mode="import", source="offline", stage="cleanup",
               cleanup_pending=True, error_type=type(exc).__name__, chain=exception_chain(exc))
        raise
    finally:
        persist_operation(BASE_DIR)


def startup_cache_roots():
    """返回固定自有根路径，无 mkdir 或配置写入副作用。"""
    return Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "WinBox" / "update-work"

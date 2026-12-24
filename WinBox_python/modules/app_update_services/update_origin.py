"""统一识别离线安装记录，避免启动和维护误走在线验签流程。"""
import json
from pathlib import Path


def is_offline_stage(stage, journal):
    """识别新事务来源及旧版离线任务；不把缺少签名文件当作离线依据。"""
    source = journal.get("source")
    if source is not None:
        if source not in {"offline", "online"}:
            raise ValueError("Invalid update transaction source")
        return source == "offline"
    # 旧版本尚未把来源写进事务日志，但保留了明确的离线任务请求。
    job_path = Path(stage) / "job.json"
    if not job_path.exists():
        return False
    if (job_path.is_symlink() or not job_path.is_file()
            or getattr(job_path.stat(), "st_file_attributes", 0) & 0x400
            or job_path.stat().st_size > 65536):
        raise ValueError("Unsafe update task metadata")
    job = json.loads(job_path.read_text(encoding="utf-8"))
    archive = job.get("offline_archive")
    return isinstance(archive, str) and Path(archive).is_absolute() and not job.get("recover")

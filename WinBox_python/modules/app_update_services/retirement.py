"""\u65e7\u5ba2\u6237\u7aef\u5347\u7ea7\u540e\uff0c\u901a\u8fc7\u5df2\u9a8c\u7b7e\u76ee\u5f55\u548c\u539f\u6709\u4e8b\u52a1\u8865\u6e05\u7406\u5b98\u65b9\u65e7\u6587\u4ef6\u3002"""
import json,re
from pathlib import Path
from .catalog import BASELINE,parse_catalog
from .manifest import verify_manifest
from .trust import PUBLIC_KEY
from .planner import make_plan
from .transaction import apply,atomic_json
from .diagnostics import record,begin_operation,exception_chain


def cleanup_retired(root,cancel=lambda:False):
    """\u4ec5\u5904\u7406\u5df2\u5b8c\u6210\u7684\u5f53\u524d\u7248\u672c\uff1b\u4e0d\u66ff\u6362\u7a0b\u5e8f\uff0c\u4e0d\u8df3\u8fc7\u6307\u7eb9\u3001\u5907\u4efd\u6216\u56de\u6eda\u3002"""
    root=Path(root);cache=root/'.winbox-update';baseline=root/BASELINE
    if cancel() or not cache.is_dir() or cache.is_symlink() or not baseline.is_file():return
    from modules.platform_services.app_update_maintenance import installation_lock
    try:
        with installation_lock(root):
            if (cache/'active.json').exists():return
            installed=json.loads(baseline.read_text(encoding='utf-8'))
            for stage in cache.iterdir():
                if cancel():return
                if not stage.is_dir() or stage.is_symlink() or getattr(stage.stat(),'st_file_attributes',0)&0x400 or not re.fullmatch('[a-f0-9]{64}',stage.name):continue
                try:
                    def read(name,limit):
                        path=stage/name
                        if path.is_symlink() or not path.is_file() or getattr(path.stat(),'st_file_attributes',0)&0x400 or path.stat().st_size>limit:raise ValueError('Unsafe maintenance metadata')
                        return path.read_bytes()
                    journal=json.loads(read('journal.json',8*1024*1024))
                    if journal.get('state')!='complete':continue
                    from .update_origin import is_offline_stage
                    if is_offline_stage(stage,journal):continue
                    release=verify_manifest(read('manifest.json',65536),PUBLIC_KEY)
                    if (release.version,release.resource_revision)!=(installed.get('version'),installed.get('resource_revision',0)):continue
                    if release.catalog_sha256!=stage.name:raise ValueError('Maintenance identity mismatch')
                    catalog=parse_catalog(read('catalog.json',8*1024*1024),release)
                    if not catalog.get('retired_candidates'):continue
                    marker=stage/'retirement.json'
                    if marker.exists():
                        done=json.loads(read('retirement.json',4096))
                        if done.get('catalog_sha256')==stage.name and done.get('state')=='complete':return
                    begin_operation('retired_cleanup',release.version)
                    plan=make_plan(root,catalog,cancel)
                    if plan['conflicts'] or plan['files']:
                        record('retired_cleanup_deferred',conflict_count=len(plan['conflicts']));return
                    if not plan['removed']:
                        atomic_json(marker,{'catalog_sha256':stage.name,'state':'complete'});return
                    if cancel():return
                    apply(root,stage,catalog)
                    atomic_json(marker,{'catalog_sha256':stage.name,'state':'complete'})
                    record('retired_cleanup_completed',removed_count=len(plan['removed']))
                    return
                except (OSError,ValueError,KeyError,TypeError) as exc:
                    record('retired_cleanup_failed',error_type=type(exc).__name__,chain=exception_chain(exc))
    except OSError:
        record('retired_cleanup_deferred',error='installer_busy')

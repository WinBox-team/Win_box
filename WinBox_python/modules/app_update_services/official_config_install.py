"""Apply publisher item snapshots after upgrading older WinBox clients."""
import base64
import json
import os
import re
import tempfile
from pathlib import Path

from .catalog import BASELINE, parse_catalog
from .manifest import verify_manifest
from .official_config_merge import CONFIG_NAMES, merge_config
from .transaction import atomic_json
from .trust import PUBLIC_KEY


def _read(path, limit):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or getattr(path.stat(), 'st_file_attributes', 0) & 0x400:
        raise ValueError('Unsafe or missing configuration: ' + str(path))
    if path.stat().st_size > limit:
        raise ValueError('Configuration exceeds size limit: ' + str(path))
    return path.read_bytes()


def _safe_dir(path):
    path = Path(path)
    if path.is_symlink() or (path.exists() and getattr(path.stat(), 'st_file_attributes', 0) & 0x400):
        raise ValueError('Linked configuration directory: ' + str(path))
    return path


def _write(path, data):
    path = Path(path)
    if path.is_symlink():
        raise ValueError('Linked configuration: ' + str(path))
    fd, name = tempfile.mkstemp(prefix=path.name + '.official-', suffix='.tmp', dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.is_file() and not temporary.is_symlink():
            temporary.unlink()


def _restore(root, journal):
    config_dir = _safe_dir(Path(root) / 'config')
    for name, before in journal['before'].items():
        if name not in CONFIG_NAMES:
            raise ValueError('Invalid configuration backup')
        target = config_dir / name
        if target.is_symlink():
            raise ValueError('Linked configuration: ' + str(target))
        if before is None:
            if target.is_file():
                target.unlink()
        else:
            _write(target, base64.b64decode(before, validate=True))


def apply_snapshot(root, stage, configs, snapshot_id, official_ids=None):
    """Apply a validated snapshot and keep recoverable pre-update configuration."""
    root, stage = Path(root), Path(stage)
    config_dir = _safe_dir(root / 'config')
    if not config_dir.is_dir() or set(configs) != set(CONFIG_NAMES):
        raise ValueError('Incomplete official configuration snapshot')
    marker = stage / 'official-config-merge.json'
    if marker.exists():
        saved = json.loads(_read(marker, 12_000_000).decode('utf-8'))
        if saved.get('snapshot_id') != snapshot_id:
            raise ValueError('Configuration snapshot identity mismatch')
        if saved.get('state') == 'complete':
            return False
        if saved.get('state') == 'applying':
            _restore(root, saved)
        elif saved.get('state') != 'rolled_back':
            raise ValueError('Invalid configuration merge journal')
    if official_ids is None:
        official_ids = {}
    if not isinstance(official_ids, dict) or any(name not in CONFIG_NAMES or not isinstance(ids, list) or any(not isinstance(i, str) or not i for i in ids) for name, ids in official_ids.items()):
        raise ValueError("Invalid official configuration history")
    before, outputs = {}, {}
    for name in CONFIG_NAMES:
        target = config_dir / name
        raw = _read(target, 2_000_000) if target.exists() else None
        before[name] = base64.b64encode(raw).decode('ascii') if raw is not None else None
        local = json.loads(raw.decode('utf-8-sig')) if raw is not None else {}
        result = merge_config(name, local, configs[name], official_ids.get(name, []))
        outputs[name] = (json.dumps(result, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    journal = {'snapshot_id': snapshot_id, 'state': 'applying', 'before': before}
    atomic_json(marker, journal)
    try:
        for name, data in outputs.items():
            _write(config_dir / name, data)
        journal['state'] = 'complete'
        atomic_json(marker, journal)
    except BaseException:
        _restore(root, journal)
        journal['state'] = 'rolled_back'
        atomic_json(marker, journal)
        raise
    return True


def apply_inplace_snapshot(root, stage, catalog):
    """就地安装完成后应用本批次明确携带的官方配置快照，旧快照不重复合并。"""
    if catalog.get("config_revision") != catalog.get("resource_revision"):
        return False
    configs = catalog.get("official_configs")
    if configs is None:
        return False
    if not isinstance(configs, dict):
        raise ValueError("Invalid official configuration snapshot")
    stage = Path(stage)
    return apply_snapshot(root, stage, configs, stage.name, catalog.get("official_config_ids"))


def apply_completed_update(root):
    """Find the signed completed release for the installed version and merge once."""
    root = Path(root)
    cache = _safe_dir(root / '.winbox-update')
    baseline = root / BASELINE
    if not cache.is_dir() or not baseline.is_file() or (cache / 'active.json').exists():
        return False
    installed = json.loads(_read(baseline, 8_000_000).decode('utf-8'))
    from modules.platform_services.app_update_maintenance import installation_lock
    with installation_lock(root):
        for stage in cache.iterdir():
            if not stage.is_dir() or stage.is_symlink() or getattr(stage.stat(), 'st_file_attributes', 0) & 0x400:
                continue
            if not re.fullmatch('[a-f0-9]{64}', stage.name):
                continue
            journal_path = stage / 'journal.json'
            if not journal_path.is_file():
                continue
            journal = json.loads(_read(journal_path, 8_000_000).decode('utf-8'))
            if journal.get('state') != 'complete':
                continue
            from .update_origin import is_offline_stage
            if is_offline_stage(stage, journal):
                # 离线导入保留本机配置，不存在在线签名配置快照可供合并。
                continue
            release = verify_manifest(_read(stage / 'manifest.json', 65536), PUBLIC_KEY)
            if (release.version, release.resource_revision) != (installed.get('version'), installed.get('resource_revision', 0)):
                continue
            if release.catalog_sha256 != stage.name:
                raise ValueError('Configuration snapshot signature mismatch')
            catalog = parse_catalog(_read(stage / 'catalog.json', 8_000_000), release)
            configs = catalog.get('official_configs')
            if configs is None:
                raise ValueError('Official configuration snapshot is missing from the update')
            if not isinstance(configs, dict):
                raise ValueError('Invalid official configuration snapshot')
            return apply_snapshot(root, stage, configs, stage.name, catalog.get("official_config_ids"))
    return False

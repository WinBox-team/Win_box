"""Windows \u66f4\u65b0\u5668\u542f\u52a8\u4e0e\u8fdb\u7a0b\u9000\u51fa\u5c4f\u969c\u3002"""
import ctypes
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from ctypes import wintypes
from modules.app_update_services.transaction import atomic_json


def wait_for_parent(pid,expected,timeout=90000):
    """\u7b49\u5f85\u6307\u5b9a\u5b89\u88c5\u7684\u7236\u8fdb\u7a0b\u9000\u51fa\uff0c\u4e0d\u6740\u8fdb\u7a0b\u4e5f\u4e0d\u5faa\u73af\u8bd5\u5199\u9501\u5b9a\u6587\u4ef6\u3002"""
    kernel=ctypes.WinDLL("kernel32",use_last_error=True)
    kernel.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]; kernel.OpenProcess.restype=wintypes.HANDLE
    kernel.CloseHandle.argtypes=[wintypes.HANDLE]
    kernel.QueryFullProcessImageNameW.argtypes=[wintypes.HANDLE,wintypes.DWORD,wintypes.LPWSTR,ctypes.POINTER(wintypes.DWORD)]
    kernel.WaitForSingleObject.argtypes=[wintypes.HANDLE,wintypes.DWORD]; kernel.WaitForSingleObject.restype=wintypes.DWORD
    handle=kernel.OpenProcess(0x100000|0x1000,False,pid)
    if not handle:
        if ctypes.get_last_error()==87: return
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        # A signaled process handle is already safe even if its image metadata was released.
        state=kernel.WaitForSingleObject(handle,0)
        if state==0: return
        if state==0xFFFFFFFF: raise ctypes.WinError(ctypes.get_last_error())
        buffer=ctypes.create_unicode_buffer(32768); length=wintypes.DWORD(len(buffer))
        if not kernel.QueryFullProcessImageNameW(handle,0,buffer,ctypes.byref(length)):
            error=ctypes.get_last_error()
            # The parent can exit between the first wait and the identity query.
            if kernel.WaitForSingleObject(handle,0)==0: return
            raise ctypes.WinError(error)
        if Path(buffer.value).resolve()!=Path(expected).resolve(): raise ValueError("Parent process does not belong to this installation")
        if kernel.WaitForSingleObject(handle,timeout)!=0: raise TimeoutError("WinBox did not finish exiting")
    finally: kernel.CloseHandle(handle)


def prepare_helper(root, stage):
    """下载后在后台准备独立启动器和事务工作程序。"""
    root=Path(root).resolve();stage=Path(stage).resolve()
    if stage.parent!=root/'.winbox-update' or len(stage.name)!=64:raise ValueError('Invalid helper staging location')
    for name in ('WinBoxUpdater.exe','WinBoxUpdateWorker.exe'):
        source=root/'resources'/name;target=stage/name
        if target.is_symlink():raise ValueError('Linked helper staging file')
        if not source.is_file():
            if name=='WinBoxUpdater.exe':raise FileNotFoundError('Independent update helper is missing')
            continue
        if not target.is_file() or (target.stat().st_size,target.stat().st_mtime_ns)!=(source.stat().st_size,source.stat().st_mtime_ns):
            shutil.copy2(source,target)


def launch_helper(root,stage,recover=False,appearance=None,desktop_archive=None,
                  offline_archive=None,offline_manifest=None):
    """\u5c06\u5355\u6587\u4ef6\u66f4\u65b0\u5668\u590d\u5236\u5230\u6682\u5b58\u76ee\u5f55\uff0c\u907f\u514d\u9501\u4f4f\u73b0\u5f79\u7a0b\u5e8f\u3002"""
    root=Path(root).resolve(); stage=Path(stage).resolve()
    if not getattr(sys,"frozen",False) or Path(sys.executable).resolve()!=root/"WinBox.exe":
        raise ValueError("Automatic installation is available only in the packaged application")
    if stage.parent!=root/".winbox-update" or len(stage.name)!=64: raise ValueError("Invalid update staging location")
    source=root/"resources/WinBoxUpdater.exe"; target=stage/"WinBoxUpdater.exe"
    if not recover: prepare_helper(root,stage)
    if not target.is_file(): raise FileNotFoundError("Independent update helper is missing")
    record={"parent_pid":os.getpid(),"recover":recover,"show_progress":True,"appearance":appearance or {}}
    if desktop_archive is not None:
        desktop=Path(desktop_archive)
        if recover or not desktop.is_absolute() or not desktop.is_dir():
            raise ValueError("Invalid desktop archive destination")
        record["desktop_archive"]=str(desktop.resolve())
    if offline_archive is not None or offline_manifest is not None:
        package=Path(offline_archive) if offline_archive is not None else Path()
        verification=Path(offline_manifest) if offline_manifest is not None else Path()
        if (recover or desktop_archive is not None or not package.is_absolute()
                or not package.is_file()
                or (offline_manifest is not None and (not verification.is_absolute() or not verification.is_file()))):
            raise ValueError("Invalid offline package request")
        record["offline_archive"]=str(package.resolve())
        if offline_manifest is not None:
            record["offline_manifest"]=str(verification.resolve())
    job=stage/"job.json"; atomic_json(job,record)
    env=os.environ.copy(); env["PYINSTALLER_RESET_ENVIRONMENT"]="1"
    from modules.config_services.config_store import user_config_dir
    env["WINBOX_USER_CONFIG_DIR"]=str(user_config_dir(root))
    args=[str(target),str(job)]
    if (stage/"WinBoxUpdateWorker.exe").is_file():
        look=appearance or {};args.extend([look.get("theme","dark.qss"),str(look.get("scale",100))])
    process=subprocess.Popen(args,cwd=str(stage),env=env,
                             stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                             creationflags=subprocess.CREATE_NO_WINDOW)
    return process.pid


def recover_interrupted_update(root):
    """\u5b58\u5728\u672a\u5b8c\u6210\u66ff\u6362\u65f6\u5148\u7531\u72ec\u7acb\u66f4\u65b0\u5668\u6062\u590d\uff0c\u5f53\u524d\u8fdb\u7a0b\u4e0d\u7ee7\u7eed\u542f\u52a8\u3002"""
    marker=Path(root)/".winbox-update/active.json"
    if not marker.is_file(): return False
    record=json.loads(marker.read_text(encoding="utf-8")); stage=marker.parent/record["stage"]
    launch_helper(root,stage,recover=True)
    return True

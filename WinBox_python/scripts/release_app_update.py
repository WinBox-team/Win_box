"""\u53d1\u5e03 WinBox \u66f4\u65b0\u7684\u65e5\u5e38\u5165\u53e3\uff1a\u5206\u914d\u7248\u672c\u3001\u6784\u5efa\u3001\u9a8c\u8bc1\u3001\u4e0a\u4f20\u3002"""
import argparse
import ast
import json
import os
import re
import subprocess
import sys
from datetime import datetime,timezone,timedelta
from pathlib import Path

ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from modules.app_update_services.transaction import atomic_json
from scripts.publish_app_update import main as publish


def allocate_version(resume=False, requested_version=None):
    """\u540c\u4e00\u6b21\u53d1\u5e03\u91cd\u8bd5\u590d\u7528\u7248\u672c\uff0c\u65b0\u53d1\u5e03\u4ec5\u9012\u589e\u6700\u540e\u4e00\u6bb5\u6570\u5b57\u3002"""
    path=ROOT/"main.py";raw=path.read_bytes();text=raw.decode("utf-8")
    current=next(n.value.value for n in ast.parse(text).body if isinstance(n,ast.Assign) and getattr(n.targets[0],"id","")=="APP_VERSION")
    state_path=ROOT/"build/app-update-logs/active-release.json"
    if resume:
        state=json.loads(state_path.read_text(encoding="utf-8"))
        if state["version"]!=current:raise ValueError("Source version differs from the allocated release")
        if requested_version is not None and requested_version!=current:raise ValueError("Requested version differs from the allocated release")
        return state,state_path
    previous = None
    if state_path.is_file():
        previous=json.loads(state_path.read_text(encoding="utf-8"))
        if previous.get("status") not in {"published","abandoned"} and previous.get("version")==current:
            raise ValueError("An allocated release exists; use --resume to retry without incrementing twice")
    match=re.fullmatch(r"(\d+(?:\.\d+)*\.)(\d+)(.*)",current)
    if not match:raise ValueError("Unexpected version format")
    version=requested_version if requested_version is not None else match[1]+str(int(match[2])+1)+match[3]
    from modules.app_update_services.manifest import version_key
    preassigned = (requested_version == current and previous is not None
                   and previous.get('status') == 'published'
                   and version_key(previous['version']) < version_key(current))
    same_base_alpha = requested_version == match[1] + match[2] + "_alpha"
    if ((version_key(version)<version_key(current) and not same_base_alpha)
            or (version_key(version)==version_key(current) and not preassigned)):
        raise ValueError("Release version must be newer than the last published version")
    pattern=rb'(APP_VERSION\s*=\s*[\x22\x27])'+re.escape(current.encode("ascii"))+rb'([\x22\x27])'
    updated,count=re.subn(pattern,lambda m:m[1]+version.encode("ascii")+m[2],raw,count=1)
    if count!=1:raise ValueError("Version declaration not uniquely identified")
    path.write_bytes(updated)
    import py_compile
    py_compile.compile(str(path),doraise=True)
    state={"version":version,"previous_version":previous["version"] if preassigned else current,"status":"allocated","pid":os.getpid(),
           "started_at":datetime.now(timezone(timedelta(hours=8))).isoformat()}
    atomic_json(state_path,state)
    return state,state_path


def main(argv=None):
    parser=argparse.ArgumentParser(description="Build and publish a verified WinBox update to the configured Cloudflare R2 service")
    parser.add_argument("--notes-file",type=Path)
    parser.add_argument("--version",help="Use the exact user-requested version instead of incrementing")
    parser.add_argument("--resume",action="store_true")
    parser.add_argument("--build-only",action="store_true")
    parser.add_argument("--scripts-only",action="store_true")
    parser.add_argument("--script",action="append",default=[],help="Explicit in-place script path; repeat for dependencies")
    parser.add_argument("--resource",action="append",default=[],help="Explicit in-place resource path (user_scripts/, images/, themes/); repeat")
    parser.add_argument("--official-config",action="store_true",help="Include the current local official configuration snapshot in this resource batch")
    args=parser.parse_args(argv)
    if args.scripts_only and (not (args.script or args.resource or args.official_config) or args.build_only or args.resume or args.version):
        parser.error("--scripts-only requires explicit --script/--resource/--official-config targets and does not rebuild or resume a program build")
    notes=args.notes_file.resolve() if args.notes_file else None
    from scripts.app_update_notes import release_notes
    version=next(n.value.value for n in ast.parse((ROOT/"main.py").read_text(encoding="utf-8")).body
                 if isinstance(n,ast.Assign) and getattr(n.targets[0],"id","")=="APP_VERSION")
    if not args.build_only:release_notes(args.version or version, notes)
    logs=ROOT/"build/app-update-logs";logs.mkdir(parents=True,exist_ok=True)
    import msvcrt
    lock=(logs/"publisher.lock").open("a+b");lock.seek(0)
    msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
    state=None
    try:
        if not args.build_only:
            from modules.platform_services.publisher_credentials import publisher_environment
            from scripts.publish_app_update import signing_key,public_key
            from modules.app_update_services.trust import PUBLIC_KEY
            env=publisher_environment()
            if not all(env.get(name) for name in ("CLOUDFLARE_ACCOUNT_ID","AWS_ACCESS_KEY_ID","AWS_SECRET_ACCESS_KEY")):
                raise ValueError("Restore the publisher credentials in Windows Credential Manager first")
            if public_key(signing_key())!=PUBLIC_KEY:raise ValueError("Publisher signing key differs from client trust")
        if args.scripts_only:
            from scripts.publish_resource_update import publish as publish_resources
            return publish_resources(args.script, notes, args.resource, args.official_config)
        state,state_path=allocate_version(args.resume, args.version)
        reuse = False
        if args.resume and state.get("descriptor"):
            from scripts.publish_app_update import read_descriptor
            from scripts import build_release
            from scripts.release_pipeline import source_inventory
            import hashlib
            current_digest = hashlib.sha256(json.dumps(source_inventory(build_release), sort_keys=True).encode()).hexdigest()
            if current_digest == state.get("build_digest"):
                read_descriptor(state["descriptor"])
                reuse = True
        if not reuse:
            state.update(status="building",pid=os.getpid());atomic_json(state_path,state)
            before=set((ROOT/"build/release-logs").glob("build_*.json"))
            output=logs/("build-update-"+state["version"]+".log")
            env=os.environ.copy();env["PYTHONIOENCODING"]="utf-8"
            with output.open("w",encoding="utf-8") as log:
                result=subprocess.run([sys.executable,str(ROOT/"scripts/build_release.py")],cwd=ROOT,env=env,
                                      stdout=log,stderr=subprocess.STDOUT,timeout=2100,creationflags=subprocess.CREATE_NO_WINDOW)
            if result.returncode:raise RuntimeError("Build failed; inspect "+str(output))
            reports=[json.loads(p.read_text(encoding="utf-8")) for p in set((ROOT/"build/release-logs").glob("build_*.json"))-before]
            report=next(r for r in reports if r.get("status")=="passed" and r.get("app_version")==state["version"])
            state.update(status="built",descriptor=report["update_descriptor"],archive=report["zip_path"],build_digest=report["source_inventory_digest"]);atomic_json(state_path,state)
        if args.build_only:return 0
        code=publish(["publish","--descriptor",state["descriptor"]]+(["--notes-file",str(notes)] if notes else []))
        if code:raise RuntimeError("Publication failed; the verified local archive is retained")
        state.update(status="published");atomic_json(state_path,state)
        return 0
    except Exception as exc:
        if state is not None:
            state.update(status="failed",error=str(exc));atomic_json(state_path,state)
        raise
    finally:
        lock.seek(0);msvcrt.locking(lock.fileno(),msvcrt.LK_UNLCK,1);lock.close()


if __name__=="__main__":
    for stream in (sys.stdout,sys.stderr):
        if stream is not None and hasattr(stream,"reconfigure"):stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())

"""\u7b7e\u540d\u3001\u53d1\u5e03\u4e0e\u90e8\u7f72 WinBox \u66f4\u65b0\u7684\u552f\u4e00\u5165\u53e3\u3002"""
from __future__ import annotations
import argparse
import base64
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from modules.app_update_services.manifest import canonical, parse_payload, verify_manifest, https_url, version_key
from modules.platform_services.publisher_credentials import read_credential, save_credential, publisher_environment
from scripts.app_update_release import file_sha256

GATEWAY = ROOT / "infra" / "update_gateway"
CHANNEL = ROOT / "config" / "app_update.json"
TRUST = ROOT / "modules" / "app_update_services" / "trust.py"


def signing_key(create=False):
    """\u79c1\u94a5\u4ec5\u4ece Windows \u51ed\u636e\u7ba1\u7406\u5668\u8bfb\u53d6\uff0c\u672a\u7ecf\u660e\u786e\u521d\u59cb\u5316\u4e0d\u65b0\u5efa\u3002"""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization
    encoded = read_credential("ED25519_PRIVATE_KEY")
    if not encoded:
        if not create:
            raise ValueError("Signing key missing; run init on the publisher computer first")
        key = Ed25519PrivateKey.generate()
        encoded = base64.b64encode(key.private_bytes(serialization.Encoding.Raw,
                                   serialization.PrivateFormat.Raw, serialization.NoEncryption())).decode("ascii")
        save_credential("ED25519_PRIVATE_KEY", encoded)
    return Ed25519PrivateKey.from_private_bytes(base64.b64decode(encoded, validate=True))


def public_key(key):
    from cryptography.hazmat.primitives import serialization
    return base64.b64encode(key.public_key().public_bytes(serialization.Encoding.Raw,
                            serialization.PublicFormat.Raw)).decode("ascii")


def initialize():
    """\u521d\u59cb\u5316\u516c\u94a5\uff0c\u62d2\u7edd\u8986\u76d6\u5df2\u53d1\u5e03\u5ba2\u6237\u7aef\u4f7f\u7528\u7684\u4fe1\u4efb\u6839\u3002"""
    import ast
    tree = ast.parse(TRUST.read_text(encoding="utf-8"))
    existing = next(node.value.value for node in tree.body
                    if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "PUBLIC_KEY")
    if existing and not read_credential("ED25519_PRIVATE_KEY"):
        raise ValueError("Existing public key has no matching private key; restore publisher credentials, do not rotate")
    value = public_key(signing_key(create=True))
    if existing and existing != value:
        raise ValueError("Existing signing key and compiled trust root differ")
    if not existing:
        raw = TRUST.read_bytes()
        TRUST.write_bytes(raw.replace(b'PUBLIC_KEY = ""', ('PUBLIC_KEY = "' + value + '"').encode("ascii")))
        import py_compile
        py_compile.compile(str(TRUST), doraise=True)
    print("Signing key ready in Windows Credential Manager; only the public key is in source")


def run_tool(args, timeout=180, environment=None, interactive=False):
    """\u6240\u6709\u53d1\u5e03\u547d\u4ee4\u5177\u6709\u8d85\u65f6\uff0c\u5b50\u8fdb\u7a0b\u4e0d\u663e\u793a\u63a7\u5236\u53f0\u3002"""
    environment = publisher_environment() if environment is None else environment
    environment["npm_config_prefix"] = str(GATEWAY)
    result = subprocess.run(args, cwd=GATEWAY, env=environment, timeout=timeout,
                            capture_output=not interactive, text=True, encoding="utf-8", errors="replace",
                            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    if result.returncode:
        # Do not include child process arguments or credential-bearing environment values.
        output = (result.stdout or "") + (result.stderr or "")
        for name in ("AWS_SECRET_ACCESS_KEY", "AWS_ACCESS_KEY_ID", "CLOUDFLARE_API_TOKEN"):
            if environment.get(name):
                output = output.replace(environment[name], "[redacted]")
        raise RuntimeError(output[-6000:] or "Publisher command failed")
    return result.stdout or ""


def wrangler(*arguments, interactive=False):
    entry = GATEWAY / "node_modules" / "wrangler" / "bin" / "wrangler.js"
    if not entry.is_file():
        raise ValueError("Run npm install in infra/update_gateway first")
    return run_tool(["node", str(entry), *arguments], timeout=600 if interactive else 180, interactive=interactive)


def read_descriptor(path):
    """\u53ea\u63a5\u53d7\u5df2\u9a8c\u8bc1\u6784\u5efa\u62a5\u544a\u5bf9\u5e94\u7684\u53d1\u5e03\u5305\u3002"""
    path = Path(path).resolve()
    if path.parent != ROOT / "dist" or not path.name.endswith(".release.json"):
        raise ValueError("Use a generated dist/*.release.json descriptor")
    descriptor = json.loads(path.read_text(encoding="utf-8"))
    archive = path.parent / descriptor["archive"]
    if archive.parent != path.parent or not archive.is_file():
        raise ValueError("Invalid archive location")
    version_key(descriptor["version"])
    if not re.fullmatch(r"WinBox_v" + re.escape(descriptor["version"]) + r"_\d{8}_\d{4}\.zip", archive.name):
        raise ValueError("Archive name does not match version")
    if descriptor["size"] != archive.stat().st_size or descriptor["sha256"] != file_sha256(archive):
        raise ValueError("Archive has changed since build validation")
    reports = (ROOT / "build" / "release-logs").glob("build_*.json")
    for report in reports:
        state = json.loads(report.read_text(encoding="utf-8"))
        if (state.get("status") == "passed" and state.get("exit_code") == 0
                and Path(state.get("zip_path", "")).resolve() == archive
                and state.get("app_version") == descriptor["version"]
                and state.get("zip_bytes") == descriptor["size"]
                and state.get("update_descriptor") == str(path)):
            return descriptor, archive
    raise ValueError("No successful build report matches this archive")


def prepare(descriptor_path, notes_file, previous=None, base_sha256=None):
    """\u4f7f\u7528\u5df2\u9a8c\u8bc1\u5305\u751f\u6210\u7b7e\u540d\u6e05\u5355\uff0c\u4e0d\u6539\u52a8\u7ebf\u4e0a\u72b6\u6001\u3002"""
    descriptor, archive = read_descriptor(descriptor_path)
    config = json.loads(CHANNEL.read_text(encoding="utf-8"))
    manifest_url = https_url(config["manifest_url"])
    if not manifest_url.endswith("/manifest") or not config.get("enabled"):
        raise ValueError("Configure the deployed /manifest URL first")
    from scripts.app_update_notes import release_notes
    notes = release_notes(descriptor["version"], notes_file)
    key = "files/" + descriptor["sha256"] + "/" + archive.name
    payload = {name: descriptor[name] for name in ("schema", "product", "platform", "version", "sha256", "size")}
    payload.update(notes=notes, url=manifest_url.removesuffix("/manifest") + "/" + key,
                   published_at=datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"))
    folder = ROOT / "build" / "app-update-publish" / (descriptor["version"] + "_" + descriptor["sha256"][:12])
    folder.mkdir(parents=True, exist_ok=True)
    objects = {}
    if __import__("zipfile").is_zipfile(archive):
        from scripts.app_update_catalog import artifacts
        from modules.app_update_services.catalog import parse_catalog
        catalog, objects, reference = artifacts(archive, folder, payload, previous)
        payload.update(reference)
        parse_catalog(canonical(catalog), parse_payload(payload))
    else:
        raise ValueError("Published archive must be a verified ZIP")
    parse_payload(payload)
    private = signing_key()
    from modules.app_update_services.trust import PUBLIC_KEY
    if public_key(private) != PUBLIC_KEY:
        raise ValueError("Publisher key differs from the compiled trust root")
    envelope = {"payload": payload, "signature": base64.b64encode(private.sign(canonical(payload))).decode("ascii")}
    data = canonical(envelope)
    verify_manifest(data, PUBLIC_KEY)
    folder = ROOT / "build" / "app-update-publish" / (descriptor["version"] + "_" + descriptor["sha256"][:12])
    folder.mkdir(parents=True, exist_ok=True)
    manifest = folder / "manifest.json"
    manifest.write_bytes(data)
    job = {"archive": str(archive), "key": key, "manifest": str(manifest),
           "sha256": descriptor["sha256"], "size": descriptor["size"], "publicKey": PUBLIC_KEY,
           "objects": list(objects.values()), "base_sha256": base_sha256}
    job_path = folder / "publish-job.json"
    job_path.write_text(json.dumps(job, indent=2), encoding="utf-8")
    return job_path



def verify_preview_public(job,channels):
    """\u5185\u6d4b\u7248\u4ece\u5b58\u50a8\u7aef\u9a8c\u7b7e\uff0c\u533f\u540d\u6838\u5bf9\u516c\u5f00\u76ee\u5f55\u548c\u5b8c\u6574\u5305\uff0c\u4e0d\u8bfb\u53d6\u5ba2\u6237\u7aef\u5185\u6d4b\u7801\u3002"""
    import requests,hashlib
    from modules.app_update_services.trust import PUBLIC_KEY
    from modules.app_update_services.catalog import parse_catalog
    raw=Path(job['manifest']).read_bytes()
    release=verify_manifest(raw,PUBLIC_KEY)
    remote,_,fingerprint=read_previous()
    if remote!=json.loads(raw)['payload'] or fingerprint!=hashlib.sha256(raw).hexdigest():
        raise ValueError('Signed storage channel differs from the prepared publication')
    if (release.sha256,release.size)!=(job['sha256'],job['size']):raise ValueError('Package identity differs from the signed release')
    last=None
    for channel in channels:
        try:
            with requests.Session() as session:
                session.trust_env=False
                proxies={'http':channel.proxy_url,'https':channel.proxy_url} if channel.proxy_url else {}
                with session.head(release.url,proxies=proxies,timeout=(5,15),allow_redirects=False) as response:
                    if response.status_code!=200 or int(response.headers.get('Content-Length',-1))!=release.size:
                        raise ValueError('Anonymous package HEAD verification failed')
                with session.get(release.url,headers={'Range':'bytes=0-63'},proxies=proxies,timeout=(5,20),stream=True,allow_redirects=False) as response:
                    if response.status_code!=206 or response.headers.get('Content-Range')!='bytes 0-63/'+str(release.size):raise ValueError('Anonymous package range verification failed')
                    block=b''.join(response.iter_content(64))
                    if len(block)!=64 or block[:2]!=b'PK':raise ValueError('Invalid anonymous ZIP response')
                if release.catalog_url:
                    with session.get(release.catalog_url,proxies=proxies,timeout=(5,20),stream=True,allow_redirects=False) as response:
                        if response.status_code!=200:raise ValueError('Anonymous catalog verification failed')
                        data=bytearray()
                        for block in response.iter_content(8192):
                            data.extend(block)
                            if len(data)>release.catalog_size:raise ValueError('Public catalog exceeds signed size')
                    parse_catalog(data,release)
            print('Signed storage manifest, anonymous catalog and ZIP download verified')
            return
        except requests.exceptions.SSLError as exc:raise ValueError('Public verification TLS validation failed') from exc
        except requests.RequestException as exc:last=type(exc).__name__
    raise ValueError('Anonymous public verification failed: '+str(last))


def verify_public(job_path):
    """\u53d1\u5e03\u540e\u4ece\u5ba2\u6237\u7aef\u5730\u5740\u56de\u8bfb\u5e76\u9a8c\u7b7e\uff0c\u786e\u8ba4\u7528\u6237\u53ef\u83b7\u53d6\u8fd9\u4e00\u7248\u3002"""
    import requests
    from cryptography.exceptions import InvalidSignature
    from modules.app_update_services.trust import PUBLIC_KEY
    from modules.app_update_services.manifest import MAX_MANIFEST_BYTES
    from modules.network_policy import allowed_channels
    job = json.loads(Path(job_path).read_text(encoding="utf-8"))
    config = json.loads(CHANNEL.read_text(encoding="utf-8"))
    url = https_url(config["manifest_url"])
    mode = config.get("network_mode", "auto")
    channels = allowed_channels(None, "direct" if mode == "direct" else "proxy")
    if not channels and mode == "auto":
        channels = allowed_channels(None, "direct")
    if not channels:
        raise ValueError("No network route is configured for public verification")
    headers={"Cache-Control":"no-cache"}
    expected=json.loads(Path(job["manifest"]).read_bytes())["payload"]
    if version_key(expected["version"])[1] < 4:
        return verify_preview_public(job,channels)
    last_error = None
    for channel in channels:
        try:
            with requests.Session() as session:
                session.trust_env = False
                proxies = {"http": channel.proxy_url, "https": channel.proxy_url} if channel.proxy_url else {}
                with session.get(url, params={"verify": __import__("hashlib").sha256(Path(job["manifest"]).read_bytes()).hexdigest()[:16]}, proxies=proxies,
                                 headers=headers, timeout=(5, 15),
                                 stream=True, allow_redirects=False) as response:
                    if response.status_code != 200:
                        raise ValueError("Published manifest is not publicly reachable (HTTP " + str(response.status_code) + ")")
                    data = bytearray()
                    for chunk in response.iter_content(8192):
                        data.extend(chunk)
                        if len(data) > MAX_MANIFEST_BYTES:
                            raise ValueError("Public manifest exceeds size limit")
            release = verify_manifest(data, PUBLIC_KEY)
            if bytes(data) != Path(job["manifest"]).read_bytes():
                raise ValueError("Public channel still points to a different signed release")
            if release.sha256 != job["sha256"] or release.size != job["size"]:
                raise ValueError("Public manifest does not match the published package")
            if release.catalog_url:
                from modules.app_update_services.catalog import parse_catalog
                with requests.Session() as catalog_session:
                    catalog_session.trust_env = False
                    with catalog_session.get(release.catalog_url, proxies=proxies, timeout=(5, 20),
                                             stream=True, allow_redirects=False) as response:
                        if response.status_code != 200:
                            raise ValueError("Published history catalog is not publicly reachable")
                        catalog_data = bytearray()
                        for block in response.iter_content(8192):
                            catalog_data.extend(block)
                            if len(catalog_data) > release.catalog_size:
                                raise ValueError("Public catalog exceeds signed size")
                parse_catalog(catalog_data, release)
            print("Public manifest signature, history catalog and package identity verified")
            return
        except InvalidSignature as exc:
            raise ValueError("Public manifest signature is invalid") from exc
        except requests.exceptions.SSLError as exc:
            raise ValueError("Public verification TLS validation failed") from exc
        except requests.RequestException as exc:
            last_error = type(exc).__name__
    raise ValueError("Public verification network failure: " + str(last_error))


def read_previous():
    """\u516c\u5171\u5165\u53e3\u53ea\u4ece\u7ebf\u4e0a\u5df2\u9a8c\u7b7e\u53d1\u5e03\u8bb0\u5f55\u627f\u63a5\u5386\u53f2\u3002"""
    import hashlib
    from modules.app_update_services.trust import PUBLIC_KEY
    from modules.app_update_services.catalog import parse_catalog
    snapshot = ROOT / "build/app-update-publish/remote-snapshot"
    snapshot.mkdir(parents=True, exist_ok=True)
    print(run_tool(["node", "r2_publish.mjs", "snapshot", str(snapshot)], timeout=180))
    remote = snapshot / "manifest.json"
    if not remote.is_file():return None, None, None
    data=remote.read_bytes(); release=verify_manifest(data,PUBLIC_KEY)
    previous=parse_catalog((snapshot/"catalog.json").read_bytes(),release) if release.catalog_url else {
        "history":[{"version":release.version,"notes":release.notes,"published_at":release.published_at}]}
    return json.loads(data)["payload"], previous, hashlib.sha256(data).hexdigest()


def configure(url):
    """\u53ea\u914d\u7f6e\u516c\u5f00\u5730\u5740\uff0c\u4e0d\u628a\u51ed\u636e\u5199\u5165\u968f\u5305\u914d\u7f6e\u3002"""
    url = https_url(url)
    if not url.endswith("/manifest"):
        raise ValueError("The update channel must end with /manifest")
    from modules.app_update_services.trust import PUBLIC_KEY
    if not PUBLIC_KEY:
        raise ValueError("Initialize signing key before enabling the channel")
    data = {"schema": 1, "enabled": True, "manifest_url": url, "network_mode": "auto"}
    CHANNEL.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description="WinBox signed Cloudflare update publisher")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    sub.add_parser("status")
    sub.add_parser("login")
    sub.add_parser("deploy")
    sub.add_parser("create-bucket")
    sub.add_parser("save-credentials")
    config = sub.add_parser("configure")
    config.add_argument("--url", required=True)
    for name in ("prepare", "publish"):
        command = sub.add_parser(name)
        command.add_argument("--descriptor", type=Path, required=True)
        command.add_argument("--notes-file", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            initialize()
        elif args.command == "status":
            environment = publisher_environment()
            print(json.dumps({name: bool(environment.get(name)) for name in
                  ("CLOUDFLARE_ACCOUNT_ID", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "CLOUDFLARE_API_TOKEN")}))
            print("Signing key saved:", bool(read_credential("ED25519_PRIVATE_KEY")))
        elif args.command == "save-credentials":
            from scripts.publisher_setup_dialog import main as setup_credentials
            return setup_credentials()
        elif args.command == "login":
            print(wrangler("login", "--browser=false", "--use-keyring", "--scopes",
                           "account:read", "user:read", "workers:write", "workers_scripts:write", interactive=True))
        elif args.command == "deploy":
            print(wrangler("deploy"))
        elif args.command == "create-bucket":
            print(wrangler("r2", "bucket", "create", "winbox-updates"))
        elif args.command == "configure":
            configure(args.url)
        else:
            previous = None
            base_sha256 = None
            if args.command == "publish":
                _, previous, base_sha256 = read_previous()
            job = prepare(args.descriptor, args.notes_file, previous, base_sha256)
            print("Prepared:", job)
            if args.command == "publish":
                print(run_tool(["node", "r2_publish.mjs", "publish", str(job)], timeout=3000))
                verify_public(job)
                from scripts.local_build_storage import finalize_local_publication
                try:
                    print("Local temporary payload bytes reclaimed:", finalize_local_publication(ROOT, job))
                except (OSError, ValueError) as error:
                    print("Local temporary cleanup deferred:", type(error).__name__, file=sys.stderr)
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        print("WinBox publication failed: " + str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    raise SystemExit(main())

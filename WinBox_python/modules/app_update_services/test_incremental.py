"""Offline release history, per-file updates and persistent rollback regressions."""
import base64
import hashlib
import json
import os
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path
from unittest.mock import patch
from dataclasses import replace
from modules.app_update_services.catalog import parse_catalog,managed_path,history_items,history_text,BASELINE
from modules.app_update_services.manifest import Release,canonical
from modules.app_update_services.planner import make_plan
from modules.app_update_services.transfer import unpack_blob
from modules.app_update_services.transaction import apply,rollback,atomic_json
from scripts.app_update_catalog import artifacts


def entry(path,body):
    zipped=zlib.compress(body,6)
    return dict(path=path,sha256=hashlib.sha256(body).hexdigest(),size=len(body),
                blob_sha256=hashlib.sha256(zipped).hexdigest(),blob_size=len(zipped))


class IncrementalTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)/"installed";self.root.mkdir()
        self.stage=self.root/".winbox-update"/("a"*64);self.stage.mkdir(parents=True)
        self.addCleanup(patch.stopall)
        patch.dict(os.environ,{"WINBOX_USER_CONFIG_DIR":str(Path(self.temp.name)/"user")}).start()
        self.old=b"old program";self.new=b"new program";self.script=b"print('new script')\n"
        (self.root/"WinBox.exe").write_bytes(self.old)
        self.entries=[entry("WinBox.exe",self.new),entry("user_scripts/download_link/provider.py",self.script)]
        self.catalog={"schema":1,"version":"2.0.12_alpha","files":self.entries,"retired":[],
                      "history":[{"version":f"2.0.{n}_alpha","notes":f"Changes {n}","published_at":"2026-10-19T12:00:00+08:00"} for n in range(8,13)],
                      "migrations":[{"version":f"2.0.{n}_alpha","file":"settings.ini","defaults":{"ui":{f"new_{n}":str(n),"theme":"default"}}} for n in range(9,13)]}
        for item,body in zip(self.entries,[self.new,self.script]):(self.stage/(item["sha256"]+".file")).write_bytes(body)
        atomic_json(self.root/BASELINE,{"version":"2.0.8_alpha","files":[{"path":"WinBox.exe","sha256":hashlib.sha256(self.old).hexdigest(),"size":len(self.old)}]})

    def release(self,data):
        return Release(self.catalog["version"],"notes","https://example.com/full.zip","b"*64,100,"2026-10-19T12:00:00+08:00",
                       "https://example.com/catalog/a.json",hashlib.sha256(data).hexdigest(),len(data))

    def test_signed_catalog_history_across_four_versions(self):
        data=canonical(self.catalog);parsed=parse_catalog(data,self.release(data))
        stable={"history":[{"version":f"2.0.{n}","notes":f"Changes {n}","published_at":"2026-10-19T12:00:00+08:00"} for n in range(8,13)]}
        text=history_text(stable,"2.0.8")
        for n in range(9,13):self.assertIn(f"Changes {n}",text)
        self.assertNotIn("Changes 8",text)
        self.assertIn("Changes 8",history_text(stable,"2.0.12",True))
        with self.assertRaises(ValueError):parse_catalog(data+b" ",self.release(data))

    def test_preview_versions_are_hidden_from_update_history(self):
        """alpha/beta/rc 不出现在用户可见的更新日志，包括全部历史视图。"""
        catalog={"history":[{"version":"2.0.8_alpha","notes":"Alpha prose","published_at":"2026-10-18"},
                            {"version":"2.1.0_beta","notes":"Beta prose","published_at":"2026-10-19"},
                            {"version":"2.2.0_rc1","notes":"Candidate prose","published_at":"2026-10-20"},
                            {"version":"2.3.0","notes":"Stable prose","published_at":"2026-10-21"}]}
        self.assertEqual(history_text(catalog,"2.0.7",True),"2.3.0  2026-10-21\nStable prose")
        self.assertNotIn("Alpha prose",history_text(catalog,"2.0.7_alpha",True))
        self.assertNotIn("Beta prose",history_text(catalog,"2.0.7_alpha",True))
        self.assertNotIn("Candidate prose",history_text(catalog,"2.0.7_alpha",True))

    def test_alpha_current_default_view_still_shows_stable_history(self):
        """当前为 alpha 时默认视图列出正式版历史，不被 alpha 的数字版本清空。"""
        catalog={"history":[{"version":"2.0.1","notes":"Stable one","published_at":"2026-10-18"},
                            {"version":"2.0.2","notes":"Stable two","published_at":"2026-10-19"},
                            {"version":"2.0.3_alpha","notes":"Alpha noise","published_at":"2026-10-20"}]}
        text=history_text(catalog,"2.0.3_alpha")
        self.assertIn("Stable one",text);self.assertIn("Stable two",text)
        self.assertNotIn("Alpha noise",text)

    def test_resource_revision_history_title_is_readable(self):
        """资源批次标题应显示中文说明，不得出现问号占位符。"""
        catalog={"history":[{"version":"2.5.1","resource_revision":2,
                             "notes":"Resource changes","published_at":"2026-12-17"}]}
        items=history_items(catalog,"2.5.0",all_versions=True)
        self.assertEqual(items[0]["title"],"2.5.1 (资源更新 2)  2026-12-17")
        self.assertIn("2.5.1 (资源更新 2)",history_text(catalog,"2.5.0",all_versions=True))
        self.assertNotIn("????",items[0]["title"])

    def test_protected_paths_and_windows_aliases(self):
        for path in ("config/settings.ini","../WinBox.exe","resources/../config/x","resources/NUL.txt",
                     "resources/file.","resources/file:stream","resources\\a",BASELINE,"images//x"):
            with self.subTest(path=path),self.assertRaises(ValueError):managed_path(path)
        changed=dict(self.catalog,files=self.entries+[dict(self.entries[0],path="winbox.exe")])
        data=canonical(changed)
        with self.assertRaises(ValueError):parse_catalog(data,self.release(data))

    def test_only_missing_or_changed_files_download(self):
        plan=make_plan(self.root,self.catalog)
        self.assertEqual(len(plan["files"]),2)
        (self.root/"WinBox.exe").write_bytes(self.new)
        plan=make_plan(self.root,self.catalog)
        self.assertEqual([item["path"] for item in plan["files"]],[self.entries[1]["path"]])
        self.assertEqual(plan["download_bytes"],self.entries[1]["blob_size"])

    def test_edited_builtin_script_is_replaced_and_extra_user_file_preserved(self):
        path=self.root/self.entries[1]["path"];path.parent.mkdir(parents=True);path.write_bytes(b"my edits")
        extra=path.with_name("custom.py");extra.write_bytes(b"my own file")
        plan=make_plan(self.root,self.catalog)
        self.assertEqual(plan["conflicts"],[])
        self.assertIn(self.entries[1]["path"],[item["path"] for item in plan["files"]])
        apply(self.root,self.stage,self.catalog)
        self.assertEqual(path.read_bytes(),self.script)
        self.assertEqual(extra.read_bytes(),b"my own file")

    def test_cross_version_install_and_missing_defaults_preserve_user_values(self):
        config=self.root/"config/settings.ini";config.parent.mkdir();config.write_text("[ui]\ntheme = my-theme\ncustom = keep\n",encoding="utf-8")
        original_json=self.root/"config/software_items.json";original_json.write_bytes(b'{"my":"data"}')
        stages=[]
        apply(self.root,self.stage,self.catalog,stage_progress=lambda phase,done=0,total=0:stages.append((phase,done,total)))
        phases=[item[0] for item in stages]
        self.assertLess(phases.index("backup"),phases.index("installing"))
        self.assertLess(phases.index("installing"),phases.index("migrating"))
        self.assertTrue(any(phase=="installing" and done==total and total>0 for phase,done,total in stages))
        self.assertEqual((self.root/"WinBox.exe").read_bytes(),self.new)
        self.assertEqual(original_json.read_bytes(),b'{"my":"data"}')
        from configparser import ConfigParser
        saved=ConfigParser();saved.read(config,encoding="utf-8")
        self.assertEqual(saved.get("ui","theme"),"my-theme")
        self.assertEqual(saved.get("ui","custom"),"keep")
        for n in range(9,13):self.assertEqual(saved.get("ui",f"new_{n}"),str(n))
        self.assertEqual(json.loads((self.stage/"journal.json").read_text())["state"],"complete")
        self.assertFalse((self.root/".winbox-update/active.json").exists())

    def test_failed_new_start_restores_program_and_exact_config_bytes(self):
        config=self.root/"config/settings.ini";config.parent.mkdir();before=b"[ui]\r\ntheme=my-theme\r\n";config.write_bytes(before)
        def fail():raise RuntimeError("new startup failed")
        with self.assertRaises(RuntimeError):apply(self.root,self.stage,self.catalog,fail)
        self.assertEqual((self.root/"WinBox.exe").read_bytes(),self.old)
        self.assertEqual(config.read_bytes(),before)
        self.assertFalse((self.root/self.entries[1]["path"]).exists())
        self.assertEqual(json.loads((self.stage/"journal.json").read_text())["state"],"rolled_back")

    def test_interrupted_transaction_is_recovered_from_journal(self):
        backup=self.stage/"backup";backup.mkdir();(backup/"0").write_bytes(self.old)
        atomic_json(self.stage/"journal.json",{"state":"applying","entries":[{"path":"WinBox.exe","before":hashlib.sha256(self.old).hexdigest()}]})
        (self.root/"WinBox.exe").write_bytes(self.new)
        rollback(self.root,self.stage)
        self.assertEqual((self.root/"WinBox.exe").read_bytes(),self.old)

    def test_retired_files_delete_only_when_unmodified_and_rollback_restores(self):
        old=self.root/"resources/retired.dll";old.parent.mkdir(exist_ok=True);old.write_bytes(b"old library")
        baseline=json.loads((self.root/BASELINE).read_text());baseline["files"].append(entry("resources/retired.dll",b"old library"));atomic_json(self.root/BASELINE,baseline)
        self.catalog["retired"]=["resources/retired.dll"]
        self.assertEqual(len(make_plan(self.root,self.catalog)["removed"]),1)
        with self.assertRaises(RuntimeError):apply(self.root,self.stage,self.catalog,lambda:(_ for _ in ()).throw(RuntimeError()))
        self.assertEqual(old.read_bytes(),b"old library")
        old.write_bytes(b"local edits")
        self.assertEqual([item["path"] for item in make_plan(self.root,self.catalog)["removed"]],["resources/retired.dll"])

    def test_unknown_retired_files_are_preserved_without_blocking_update(self):
        path=self.root/'resources/legacy.dll';path.parent.mkdir(exist_ok=True);path.write_bytes(b'unknown legacy file')
        for field in ('retired','retired_candidates'):
            with self.subTest(field=field):
                catalog=dict(self.catalog,retired=[],retired_candidates=[])
                catalog[field]=['resources/legacy.dll']
                plan=make_plan(self.root,catalog)
                self.assertEqual(plan['conflicts'],[])
                self.assertEqual(plan['removed'],[])
                self.assertEqual(path.read_bytes(),b'unknown legacy file')

    def test_signed_retired_fingerprint_requires_exact_match_and_rolls_back(self):
        path=self.root/'resources/legacy.dll';path.parent.mkdir(exist_ok=True);path.write_bytes(b'official legacy file')
        self.catalog.update(retired_candidates=['resources/legacy.dll'],
            retired_hashes={'resources/legacy.dll':hashlib.sha256(b'official legacy file').hexdigest()})
        data=canonical(self.catalog);parse_catalog(data,self.release(data))
        self.assertEqual(len(make_plan(self.root,self.catalog)['removed']),1)
        with self.assertRaises(RuntimeError):
            apply(self.root,self.stage,self.catalog,lambda:(_ for _ in ()).throw(RuntimeError()))
        self.assertEqual(path.read_bytes(),b'official legacy file')
        path.write_bytes(b'user changes')
        self.assertEqual([item["path"] for item in make_plan(self.root,self.catalog)['removed']],['resources/legacy.dll'])

    def test_retired_candidates_and_fingerprints_reject_unsafe_metadata(self):
        for values in ({'retired_candidates':['../outside']},
                       {'retired_candidates':['WinBox.exe']},
                       {'retired_hashes':{'resources/unknown.dll':'a'*64}},
                       {'retired_candidates':['resources/legacy.dll'],'retired_hashes':{'resources/legacy.dll':'bad'}}):
            with self.subTest(values=values):
                data=canonical(dict(self.catalog,**values))
                with self.assertRaises(ValueError):parse_catalog(data,self.release(data))

    def test_new_startup_cleans_verified_residue_after_legacy_upgrade(self):
        from modules.app_update_services.retirement import cleanup_retired
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives import serialization
        old=self.root/'resources/legacy.dll';old.parent.mkdir(exist_ok=True);old.write_bytes(b'official retired')
        self.catalog.update(retired_candidates=['resources/legacy.dll'],
            retired_hashes={'resources/legacy.dll':hashlib.sha256(b'official retired').hexdigest()})
        for item,body in zip(self.entries,[self.new,self.script]):
            path=self.root/item['path'];path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(body)
        atomic_json(self.root/BASELINE,{'version':self.catalog['version'],'files':self.entries})
        data=canonical(self.catalog);release=self.release(data)
        stage=self.root/'.winbox-update'/release.catalog_sha256;stage.mkdir()
        private=Ed25519PrivateKey.generate()
        public=base64.b64encode(private.public_key().public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw)).decode()
        payload=dict(schema=1,product='WinBox',platform='win-x64',version=release.version,notes='',url=release.url,
            sha256=release.sha256,size=release.size,published_at=release.published_at,
            catalog_url=release.catalog_url,catalog_sha256=release.catalog_sha256,catalog_size=release.catalog_size)
        (stage/'catalog.json').write_bytes(data)
        (stage/'manifest.json').write_bytes(canonical({'payload':payload,'signature':base64.b64encode(private.sign(canonical(payload))).decode()}))
        atomic_json(stage/'journal.json',{'state':'complete','entries':[]})
        with patch('modules.app_update_services.retirement.PUBLIC_KEY',public):
            cleanup_retired(self.root)
            self.assertFalse(old.exists())
            self.assertEqual((self.root/'WinBox.exe').read_bytes(),self.new)
            self.assertEqual(json.loads((stage/'journal.json').read_text())['state'],'complete')
            self.assertTrue((stage/'backup').is_dir())
            with patch('modules.app_update_services.retirement.make_plan') as planned:
                cleanup_retired(self.root);planned.assert_not_called()

    def test_compression_bounds_and_dual_fingerprints(self):
        data=b"a"*1000000;item=entry("resources/test",data);compressed=self.stage/"blob";compressed.write_bytes(zlib.compress(data,6));target=self.stage/"file"
        unpack_blob(compressed,target,item);self.assertEqual(target.read_bytes(),data)
        with self.assertRaises(ValueError):unpack_blob(compressed,target,dict(item,size=10))
        compressed.write_bytes(b"tampered")
        with self.assertRaises(ValueError):unpack_blob(compressed,target,item)

    def test_publish_reuses_unchanged_blob_and_accumulates_history(self):
        archive=Path(self.temp.name)/"release.zip"
        with zipfile.ZipFile(archive,"w") as zipped:
            zipped.writestr("WinBox/WinBox.exe",self.new)
            zipped.writestr("WinBox/config/settings.ini",b"never update user config")
        payload={"version":"2.0.12_alpha","notes":"latest","published_at":"2026-10-19T12:00:00+08:00","url":"https://example.com/files/a/full.zip"}
        previous={"files":[entry("resources/retired.dll",b"old")],"history":self.catalog["history"][:-1]}
        catalog,objects,reference=artifacts(archive,Path(self.temp.name)/"out",payload,previous)
        self.assertEqual(len(catalog["history"]),5)
        self.assertEqual(catalog['retired'],[])
        self.assertEqual(catalog['retired_candidates'],['resources/retired.dll'])
        self.assertEqual(catalog['retired_hashes']['resources/retired.dll'],hashlib.sha256(b'old').hexdigest())
        self.assertEqual(len(catalog["files"]),1)
        self.assertTrue(reference["catalog_sha256"])
        self.assertEqual(len(objects),2)

    def test_publish_accumulates_official_item_history(self):
        archive=Path(self.temp.name)/"history.zip"
        snapshots={name:{'items':[{'id':'new'}]} for name in ('software_items.json','quick_settings.json','command_items.json')}
        snapshots['update_settings.json']={'display_positions':{'items':[{'id':'new'}]}}
        with zipfile.ZipFile(archive,'w') as zipped:
            zipped.writestr('WinBox/WinBox.exe', self.new)
            for name,value in snapshots.items(): zipped.writestr('WinBox/config/'+name,json.dumps(value))
        payload={'version':'2.0.12_alpha','notes':'latest','published_at':'2026-10-19T12:00:00+08:00','url':'https://example.com/files/a/full.zip'}
        previous={'files':[],'history':self.catalog['history'][:-1],
                  'official_config_ids':{'quick_settings.json':['retired-earlier']},
                  'official_configs':{'quick_settings.json':{'items':[{'id':'retired-previous'}]}}}
        catalog,_,_=artifacts(archive,Path(self.temp.name)/'history-out',payload,previous)
        ids=catalog['official_config_ids']['quick_settings.json']
        self.assertTrue({'new','retired-earlier','retired-previous'}.issubset(set(ids)))
        self.assertEqual(catalog['official_configs'],snapshots)

    def test_script_only_publication_changes_no_program_binary(self):
        from scripts.publish_resource_update import prepare
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives import serialization
        from modules.app_update_services.manifest import verify_manifest
        key=Ed25519PrivateKey.generate()
        public=base64.b64encode(key.public_key().public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw)).decode()
        relative=self.entries[1]["path"]
        path=self.root/relative;path.parent.mkdir(parents=True);path.write_bytes(self.script)
        previous=dict(self.catalog,files=[self.entries[0],entry(relative,b"old provider")])
        payload=dict(schema=1,product="WinBox",platform="win-x64",version="2.0.12_alpha",notes="program",
                     url="https://example.com/files/"+"b"*64+"/WinBox_v2.0.12_alpha_20261019_1200.zip",sha256="b"*64,size=100000000,
                     published_at="2026-10-19T12:00:00+08:00",catalog_url="https://example.com/catalog/"+"c"*64+".json")
        job_path=prepare(self.root,payload,previous,"d"*64,[relative],"fixed provider only",key,public)
        job=json.loads(job_path.read_text());release=verify_manifest(Path(job["manifest"]).read_bytes(),public)
        self.assertIsNone(job["archive"]);self.assertEqual(release.version,payload["version"])
        self.assertEqual(release.resource_revision,1);self.assertEqual(len(job["objects"]),2)
        catalog_object=next(item for item in job["objects"] if item["key"].startswith("catalog/"))
        catalog=parse_catalog(Path(catalog_object["path"]).read_bytes(),release)
        self.assertEqual(catalog["files"][0]["sha256"],self.entries[0]["sha256"])
        self.assertEqual(release.notes, "")
        self.assertTrue(all(item["notes"] == "" for item in catalog["history"]))
        self.assertNotIn("fixed provider only",history_text(catalog,payload["version"],current_revision=0))
        self.assertEqual(history_text(catalog,payload["version"],current_revision=1),"")
        self.assertIsNone(prepare(self.root,payload,catalog,"d"*64,[relative],"same bytes",key,public))
        with self.assertRaises(ValueError):prepare(self.root,payload,previous,"d"*64,["WinBox.exe"],"bad",key,public)

    def test_resource_batch_publishes_images_and_official_config(self):
        from scripts.publish_resource_update import prepare
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives import serialization
        from modules.app_update_services.manifest import verify_manifest
        from modules.app_update_services.official_config_merge import CONFIG_NAMES
        key=Ed25519PrivateKey.generate()
        public=base64.b64encode(key.public_key().public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw)).decode()
        publisher=Path(self.temp.name)/"publisher"
        (publisher/"config").mkdir(parents=True)
        icon=publisher/"images/user_icons/icons_software/nekobox.png";icon.parent.mkdir(parents=True);icon.write_bytes(b"official icon")
        snapshots={name:{'items':[{'id':'mobile','name':'mobile'}]} for name in ('quick_settings.json','command_items.json')}
        snapshots['software_items.json']={'items':[{'id':'mobile','type':'folder','name':'mobile','children':[
            {'id':'android','type':'software','name':'android'}]}]}
        snapshots['update_settings.json']={'display_positions':{'items':[{'id':'mobile','name':'mobile'}]}}
        for name,value in snapshots.items():(publisher/"config"/name).write_text(json.dumps(value),encoding="utf-8")
        previous=dict(self.catalog,official_configs={name:{} for name in CONFIG_NAMES},
                      official_config_ids={name:[] for name in CONFIG_NAMES})
        payload=dict(schema=1,product="WinBox",platform="win-x64",version="2.0.12_alpha",notes="program",
                     url="https://example.com/files/"+"b"*64+"/WinBox_v2.0.12_alpha_20261019_1200.zip",sha256="b"*64,size=100000000,
                     published_at="2026-10-19T12:00:00+08:00",catalog_url="https://example.com/catalog/"+"c"*64+".json")
        job_path=prepare(publisher,payload,previous,"d"*64,[],"download items",key,public,
                         resources=["images/user_icons/icons_software/nekobox.png"],official_config=True)
        self.assertIsNotNone(job_path)
        job=json.loads(job_path.read_text())
        release=verify_manifest(Path(job["manifest"]).read_bytes(),public)
        catalog_object=next(item for item in job["objects"] if item["key"].startswith("catalog/"))
        catalog=parse_catalog(Path(catalog_object["path"]).read_bytes(),release)
        self.assertEqual(release.resource_revision,1)
        self.assertEqual(catalog["config_revision"],1)
        self.assertEqual(catalog["official_configs"],snapshots)
        self.assertIn("mobile",catalog["official_config_ids"]["software_items.json"])
        paths={item["path"] for item in catalog["files"]}
        self.assertIn("images/user_icons/icons_software/nekobox.png",paths)
        self.assertEqual(len(job["objects"]),2)
        self.assertIsNone(prepare(publisher,payload,catalog,"d"*64,[],"same",key,public,
                                  resources=["images/user_icons/icons_software/nekobox.png"],official_config=True))
        with self.assertRaises(ValueError):
            prepare(publisher,payload,catalog,"d"*64,[],"bad",key,public,resources=["config/software_items.json"])

    def test_resource_publish_uses_compiled_trust_key(self):
        """发布入口必须把编译信任公钥传给任务，不能用未定义变量。"""
        from scripts import publish_resource_update
        from scripts import publish_app_update as owner
        publisher=Path(self.temp.name)/"publisher";publisher.mkdir(parents=True)
        (publisher/"main.py").write_text('APP_VERSION = "2.0.12_alpha"\n',encoding="utf-8")
        payload={"version":"2.0.12_alpha","catalog_url":"https://example.com/catalog/c.json"}
        captured={}
        job=Path(self.temp.name)/"job.json";job.write_text("{}",encoding="utf-8")

        def fake_prepare(root,current,previous,base_sha,scripts,notes,key,public,resources,official_config):
            captured["public"]=public
            return job

        with patch.object(owner,"ROOT",publisher), \
             patch.object(owner,"read_previous",return_value=(payload,{},"d"*64)), \
             patch.object(owner,"signing_key",return_value=object()), \
             patch.object(owner,"public_key",return_value="trusted-public"), \
             patch.object(owner,"run_tool",return_value="ok"), \
             patch.object(owner,"verify_public"), \
             patch("modules.app_update_services.trust.PUBLIC_KEY","trusted-public"), \
             patch("scripts.local_build_storage.finalize_local_publication",return_value=0), \
             patch.object(publish_resource_update,"prepare",side_effect=fake_prepare):
            self.assertEqual(publish_resource_update.publish([],None,[],False),0)
        self.assertEqual(captured.get("public"),"trusted-public")


if __name__=="__main__":unittest.main()

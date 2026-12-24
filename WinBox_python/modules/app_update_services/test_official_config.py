"""Tests for preserving custom entries during signed update configuration sync."""
import base64
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from modules.app_update_services.official_config_merge import merge_config, CONFIG_NAMES
from modules.app_update_services.official_config_install import apply_snapshot, apply_completed_update
from modules.app_update_services.manifest import canonical
from modules.app_update_services.transaction import atomic_json
from modules.app_update_services.catalog import BASELINE


def configs():
    return {
        'software_items.json': {'items': [{'id':'folder','type':'folder','name':'official','children':[
            {'id':'browser','type':'software','name':'new'}, {'id':'new','type':'software','name':'new item'}]}]},
        'quick_settings.json': {'items': [{'id':'official','name':'new'}]},
        'command_items.json': {'items': [{'id':'official','name':'new'}]},
        'update_settings.json': {'display_positions': {'items':[{'id':'vm','name':'new'}], 'default_id':'vm'},
                                 'package_scan': {'custom_extensions':['.cab']}}
    }


class OfficialConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name); (self.root/'config').mkdir(); self.stage=self.root/'stage'; self.stage.mkdir()
        self.latest=configs()
        self.local={
            'software_items.json': {'ui_scale':125,'items':[{'id':'folder','type':'folder','name':'old','children':[
                {'id':'browser','type':'software','name':'old'}, {'id':'user','type':'software','name':'user'}]}]},
            'quick_settings.json': {'grid_columns':5,'items':[{'id':'official','name':'old'}, {'id':'custom','name':'user'}]},
            'command_items.json': {'items':[{'id':'custom','name':'user'}, {'id':'official','name':'old'}]},
            'update_settings.json': {'display_positions':{'items':[{'id':'vm','name':'old'},{'id':'user','name':'user'}]},
                                     'package_scan':{'custom_extensions':['.custom']}}
        }
        for name,value in self.local.items():
            (self.root/'config'/name).write_text(json.dumps(value),encoding='utf-8')

    def test_replaces_official_restores_missing_and_preserves_custom(self):
        self.assertTrue(apply_snapshot(self.root,self.stage,self.latest,'a'*64))
        def read(n): return json.loads((self.root/'config'/n).read_text(encoding='utf-8'))
        software=read('software_items.json');self.assertEqual(software['ui_scale'],125)
        items=software['items'][0]['children'];self.assertEqual([x['id'] for x in items],['browser','new','user'])
        self.assertEqual(items[0]['name'],'new')
        for name in ('quick_settings.json','command_items.json'):
            values={x['id']:x['name'] for x in read(name)['items']};self.assertEqual(values,{'official':'new','custom':'user'})
        update=read('update_settings.json');self.assertEqual([i['id'] for i in update['display_positions']['items']],['vm','user'])
        self.assertEqual(update['package_scan']['custom_extensions'],['.cab','.custom'])
        self.assertFalse(apply_snapshot(self.root,self.stage,self.latest,'a'*64))
        self.assertEqual(json.loads((self.stage/'official-config-merge.json').read_text(encoding='utf-8'))['state'],'complete')

    def test_moves_official_item_and_preserves_nested_custom_items(self):
        local = {'items': [{'id':'a','type':'folder','children':[{'id':'app','type':'software'},
                 {'id':'user','type':'software'}, {'id':'retired','type':'folder','children':[{'id':'kept','type':'software'}]}]},
                 {'id':'b','type':'folder','children':[]}]}
        official = {'items':[{'id':'a','type':'folder','children':[]},
                    {'id':'b','type':'folder','children':[{'id':'app','type':'software','name':'new'}]}]}
        result = merge_config('software_items.json', local, official, ['retired'])['items']
        self.assertEqual([x['id'] for x in result[0]['children']], ['user','kept'])
        self.assertEqual([x['id'] for x in result[1]['children']], ['app'])
        self.assertEqual(result[1]['children'][0]['name'], 'new')

    def test_moved_official_folder_inside_custom_folder_keeps_its_custom_child(self):
        local={'items':[{'id':'custom-folder','type':'folder','children':[{'id':'official-folder','type':'folder','children':[{'id':'custom-child','type':'software'}]}]}]}
        official={'items':[{'id':'official-folder','type':'folder','children':[]}]}
        result=merge_config('software_items.json',local,official)['items']
        self.assertEqual(result[0]['children'][0]['id'],'custom-child')
        self.assertEqual(result[1]['id'],'custom-folder')
        self.assertEqual(result[1]['children'],[])

    def test_retired_official_items_are_removed_but_custom_survives(self):
        for name in ('quick_settings.json','command_items.json','update_settings.json'):
            local = {'items':[{'id':'removed'},{'id':'user'}]}
            official = {'items':[{'id':'new'}]}
            if name == 'update_settings.json':
                local = {'display_positions':local}; official = {'display_positions':official}
            result = merge_config(name, local, official, ['removed'])
            items = result['display_positions']['items'] if name == 'update_settings.json' else result['items']
            self.assertEqual({item['id'] for item in items}, {'user','new'})

    def test_failure_rolls_back_exact_originals_and_can_retry(self):
        from modules.app_update_services import official_config_install as impl
        before={n:(self.root/'config'/n).read_bytes() for n in CONFIG_NAMES}
        actual=impl._write; failed=[False]
        def fail_once(path,data):
            if Path(path).name=='quick_settings.json' and not failed[0]:
                failed[0]=True;raise OSError('simulated failure')
            return actual(path,data)
        with patch.object(impl,'_write',side_effect=fail_once):
            with self.assertRaises(OSError):apply_snapshot(self.root,self.stage,self.latest,'b'*64)
        self.assertEqual(before,{n:(self.root/'config'/n).read_bytes() for n in CONFIG_NAMES})
        self.assertTrue(apply_snapshot(self.root,self.stage,self.latest,'b'*64))

    def test_legacy_user_items_without_ids_are_preserved(self):
        self.local['quick_settings.json']['items'].append({'name':'legacy custom'})
        path=self.root/'config/quick_settings.json'
        path.write_text(json.dumps(self.local['quick_settings.json']),encoding='utf-8')
        apply_snapshot(self.root,self.stage,self.latest,'e'*64)
        items=json.loads(path.read_text(encoding='utf-8'))['items']
        item=next(item for item in items if item.get('name')=='legacy custom')
        self.assertTrue(item.get('id'))

    def test_duplicate_ids_stop_without_touching_config(self):
        self.latest['quick_settings.json']['items'].append({'id':'official','name':'duplicate'})
        before={n:(self.root/'config'/n).read_bytes() for n in CONFIG_NAMES}
        with self.assertRaises(ValueError):apply_snapshot(self.root,self.stage,self.latest,'c'*64)
        self.assertEqual(before,{n:(self.root/'config'/n).read_bytes() for n in CONFIG_NAMES})

    def test_completed_cache_cleans_tools_and_preserves_recovery_metadata(self):
        from modules.app_update_services.cache import cleanup_stage
        from types import SimpleNamespace
        stage=self.root/'.winbox-update'/('d'*64);stage.mkdir(parents=True)
        atomic_json(stage/'journal.json',{'state':'complete','entries':[]})
        for name in ('manifest.json','catalog.json','WinBoxUpdater.exe','WinBoxUpdateWorker.exe'):
            (stage/name).write_bytes(b'fixture')
        with patch('modules.app_update_services.cache.verify_manifest',return_value=SimpleNamespace(catalog_sha256=stage.name)), \
             patch('modules.app_update_services.cache.parse_catalog',return_value={'files':[]}), \
             patch('modules.platform_services.app_update_runtime.cleanup_runtime',return_value=True):
            self.assertTrue(cleanup_stage(stage))
        self.assertFalse((stage/'WinBoxUpdater.exe').exists())
        self.assertFalse((stage/'WinBoxUpdateWorker.exe').exists())
        self.assertTrue((stage/'manifest.json').exists())
        self.assertTrue((stage/'journal.json').exists())

    def test_cache_retains_latest_completed_and_rollback_records(self):
        from modules.app_update_services.cache import prune_completed
        cache=self.root/'.winbox-update'; cache.mkdir()
        stages=[]
        for number,state in enumerate(('complete','complete','rolled_back','applying'),1):
            stage=cache/(str(number)*64);stage.mkdir()
            atomic_json(stage/'journal.json',{'state':state,'entries':[]})
            os.utime(stage,(number,number));stages.append(stage)
        with patch('modules.app_update_services.cache.cleanup_stage',return_value=True) as cleanup:
            prune_completed(self.root)
        calls={call.args[0].name[0]:call.kwargs['remove_metadata'] for call in cleanup.call_args_list}
        self.assertEqual(calls,{'1':True,'2':False,'3':False})
        atomic_json(cache/'active.json',{'stage':stages[3].name})
        with patch('modules.app_update_services.cache.cleanup_stage') as cleanup:
            prune_completed(self.root);cleanup.assert_not_called()

    def test_old_client_completed_stage_is_verified_and_merged(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives import serialization
        key=Ed25519PrivateKey.generate();public=base64.b64encode(key.public_key().public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw)).decode()
        catalog={'schema':1,'version':'2.2.2_alpha','resource_revision':0,'files':[{'path':'WinBox.exe','sha256':'a'*64,'blob_sha256':'b'*64,'size':1,'blob_size':1}],
                 'retired':[],'migrations':[],'official_configs':self.latest,
                 'history':[{'version':'2.2.2_alpha','resource_revision':0,'notes':'test','published_at':'2026-11-11T00:00:00+08:00'}]}
        data=canonical(catalog);digest=hashlib.sha256(data).hexdigest();stage=self.root/'.winbox-update'/digest;stage.mkdir(parents=True)
        payload={'schema':1,'product':'WinBox','platform':'win-x64','version':'2.2.2_alpha','notes':'test',
                 'url':'https://example.com/WinBox.zip','sha256':'a'*64,'size':1,'published_at':'2026-11-11T00:00:00+08:00',
                 'catalog_url':'https://example.com/catalog.json','catalog_sha256':digest,'catalog_size':len(data)}
        envelope={'payload':payload,'signature':base64.b64encode(key.sign(canonical(payload))).decode()}
        (stage/'manifest.json').write_bytes(canonical(envelope));(stage/'catalog.json').write_bytes(data)
        atomic_json(stage/'journal.json',{'state':'complete','entries':[]})
        baseline=self.root/BASELINE;baseline.parent.mkdir(parents=True);atomic_json(baseline,{'version':'2.2.2_alpha','files':[]})
        with patch('modules.app_update_services.official_config_install.PUBLIC_KEY',public):
            self.assertTrue(apply_completed_update(self.root))
            self.assertFalse(apply_completed_update(self.root))
        items=json.loads((self.root/'config/software_items.json').read_text(encoding='utf-8'))['items'][0]['children']
        self.assertEqual([x['id'] for x in items],['browser','new','user'])

    def test_inplace_snapshot_applies_only_marked_batches(self):
        from modules.app_update_services.official_config_install import apply_inplace_snapshot
        unmarked={'resource_revision':2,'official_configs':self.latest}
        self.assertFalse(apply_inplace_snapshot(self.root,self.stage,unmarked))
        self.assertFalse((self.stage/'official-config-merge.json').exists())
        marked=dict(unmarked,config_revision=2)
        self.assertTrue(apply_inplace_snapshot(self.root,self.stage,marked))
        items=json.loads((self.root/'config/software_items.json').read_text(encoding='utf-8'))['items'][0]['children']
        self.assertEqual([item['id'] for item in items],['browser','new','user'])
        self.assertEqual(json.loads((self.stage/'official-config-merge.json').read_text())['state'],'complete')

    def test_completed_offline_import_does_not_require_online_signature(self):
        """新旧离线事务都不能在正常启动时触发在线配置合并。"""
        stage=self.root/'.winbox-update'/('a'*64);stage.mkdir(parents=True)
        baseline=self.root/BASELINE;baseline.parent.mkdir(parents=True)
        atomic_json(baseline,{'version':'2.5.4_alpha','files':[]})
        before={name:(self.root/'config'/name).read_bytes() for name in CONFIG_NAMES}
        for legacy in (False,True):
            journal={'state':'complete','entries':[],'version':'2.5.4_alpha'}
            if not legacy:journal['source']='offline'
            atomic_json(stage/'journal.json',journal)
            atomic_json(stage/'job.json',{'offline_archive':str(self.root/'no-longer-needed.zip')})
            with self.subTest(legacy=legacy), patch('modules.app_update_services.official_config_install.verify_manifest') as verify:
                self.assertFalse(apply_completed_update(self.root))
                verify.assert_not_called()
        self.assertEqual(before,{name:(self.root/'config'/name).read_bytes() for name in CONFIG_NAMES})

    def test_incomplete_online_evidence_is_not_silently_treated_as_offline(self):
        """缺少在线签名仍报错，不用忽略文件缺失掩盖损坏的在线记录。"""
        stage=self.root/'.winbox-update'/('b'*64);stage.mkdir(parents=True)
        baseline=self.root/BASELINE;baseline.parent.mkdir(parents=True)
        atomic_json(baseline,{'version':'2.5.4_alpha','files':[]})
        atomic_json(stage/'journal.json',{'state':'complete','source':'online','entries':[]})
        with self.assertRaisesRegex(ValueError,'Unsafe or missing'):
            apply_completed_update(self.root)


if __name__=='__main__':unittest.main()

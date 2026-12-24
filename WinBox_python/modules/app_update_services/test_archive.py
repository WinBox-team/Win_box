"""Offline archive, profile isolation and post-install ordering regressions."""
import hashlib
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from contextlib import ExitStack
from modules.app_update_services.archive import create_desktop_archive
from modules.app_update_services.installer import run_install
from modules.config_services.config_store import ConfigPair, user_config_dir

class ArchiveTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(); self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.root = self.folder/'installed'; self.root.mkdir()
        self.desktop = self.folder/'desktop'; self.desktop.mkdir()
        self.primary = self.folder/'user'; self.primary.mkdir()
        environment = patch.dict(os.environ, {'WINBOX_USER_CONFIG_DIR': str(self.primary)})
        environment.start(); self.addCleanup(environment.stop)
        body = b'verified program'; (self.root/'WinBox.exe').write_bytes(body)
        self.catalog = {'version':'2.1.4_alpha', 'files':[dict(path='WinBox.exe', size=len(body), sha256=hashlib.sha256(body).hexdigest())]}
        (self.root/'config').mkdir()
        ConfigPair(self.primary/'settings.ini', self.root/'config/settings.ini').write_ini_text('[ui]\nhost_mode=false\ntheme=light.qss\n')
        (self.root/'config/settings.ini').write_text('[ui]\nhost_mode=false\ntheme=dark.qss\n', encoding='utf-8')
        (self.root/'config/app_update.json').write_text('{"schema":1,"enabled":true}', encoding='utf-8')
        for name in ('.winbox-update/cache.file','logs/debug.log','downloads/old.zip','build/temp',
                     'config/proxy_config.json.bak','user_scripts/custom.py','user_scripts/__pycache__/bad.pyc','images/custom.png'):
            path=self.root/name; path.parent.mkdir(parents=True,exist_ok=True); path.write_bytes(b'custom')

    def archive(self, **kw):
        return create_desktop_archive(self.root,self.catalog,self.desktop,**kw)

    def test_clean_archive_and_original_settings(self):
        originals={p:p.read_bytes() for p in (self.primary/'settings.ini',self.root/'config/settings.ini')}
        progress=[]; path=self.archive(progress=lambda *args:progress.append(args))
        with zipfile.ZipFile(path) as archive:
            self.assertIsNone(archive.testzip()); names=archive.namelist()
            for name in ('WinBox.exe','user_scripts/custom.py','images/custom.png','resources/app-update-baseline.json'):
                self.assertIn('WinBox/'+name,names)
            self.assertFalse(any(any(part in n for part in ('.winbox-update','downloads/','logs/','__pycache__','.bak','build/')) for n in names))
            text=archive.read('WinBox/config/settings.ini').decode('utf-8')
            self.assertIn('host_mode = true',text); self.assertIn('theme = light.qss',text)
        for p,body in originals.items():self.assertEqual(p.read_bytes(),body)
        self.assertTrue(any(p[0]=='archive_checking' and p[1]==p[2] for p in progress))
        self.assertEqual(len(list(self.desktop.iterdir())),1)

    def test_host_mode_copy_is_isolated_on_same_computer(self):
        archive=self.archive(); extracted=self.folder/'extracted'
        with zipfile.ZipFile(archive) as stream:stream.extractall(extracted)
        copy=extracted/'WinBox'
        with patch.dict(os.environ,{'LOCALAPPDATA':str(self.folder/'appdata')}):
            del os.environ['WINBOX_USER_CONFIG_DIR']
            with patch('sys.frozen',True,create=True),patch('sys.executable',str(copy/'WinBox.exe')):
                from modules.config_manager import ConfigManager
                with patch('modules.config_manager.SETTINGS_FILE',copy/'config/settings.ini'):
                    manager=ConfigManager(); config=manager.load()
                    self.assertTrue(config.getboolean('ui','host_mode'))
                    self.assertNotEqual(manager._pair.primary,self.primary/'settings.ini')
                    manager.save(config);self.assertTrue(manager._pair.primary.is_file())
            self.assertNotEqual(user_config_dir(self.root),user_config_dir(copy))
        self.assertIn('host_mode=false',(self.primary/'settings.ini').read_text(encoding='utf-8'))

    def test_cancel_timeout_and_disk_full_leave_no_partial_files(self):
        for kw,error in (({'cancel':lambda:True},InterruptedError),({'timeout':0},TimeoutError)):
            with self.subTest(kw=kw),self.assertRaises(error):self.archive(**kw)
            self.assertEqual(list(self.desktop.iterdir()),[])
        with patch('modules.app_update_services.archive.shutil.disk_usage',return_value=SimpleNamespace(free=1)):
            with self.assertRaises(ValueError):self.archive()
        self.assertEqual(list(self.desktop.iterdir()),[])

    def test_corruption_and_name_collision(self):
        first=self.archive();body=first.read_bytes();second=self.archive();self.assertNotEqual(first,second)
        (self.root/'WinBox.exe').write_bytes(b'x'*len(b'verified program'))
        with self.assertRaises(ValueError):self.archive()
        self.assertEqual(first.read_bytes(),body);self.assertEqual(len(list(self.desktop.iterdir())),2)

    def test_escape_is_rejected(self):
        self.catalog['files'][0]['path']='../outside'
        with self.assertRaises(ValueError):self.archive()
        self.assertEqual(list(self.desktop.iterdir()),[])

    def install(self,automatic=True,broken_archive=False,failed_update=False):
        stage=self.root/'.winbox-update'/('a'*64);stage.mkdir()
        for name in ('manifest.json','catalog.json'):(stage/name).write_text('{}',encoding='utf-8')
        job={'parent_pid':123}
        if automatic:job['desktop_archive']=str(self.desktop)
        (stage/'job.json').write_text(json.dumps(job),encoding='utf-8')
        restarted=[]
        def reopen(args,**kwargs):
            result=json.loads((stage/'result.json').read_text(encoding='utf-8'))
            if automatic and not broken_archive and not failed_update:self.assertTrue(Path(result['archive_path']).is_file())
            restarted.append((args,result))
        def install_files(root,stage,catalog,validate,**kwargs):
            if failed_update:raise ValueError('Fixture update failure')
            validate()
        with ExitStack() as stack:
            for target,kwargs in (
                ('modules.platform_services.app_update_install.wait_for_parent',{}),
                ('modules.app_update_services.installer.verify_manifest',{'return_value':SimpleNamespace(catalog_sha256=stage.name,version=self.catalog['version'])}),
                ('modules.app_update_services.installer.parse_catalog',{'return_value':self.catalog}),
                ('modules.app_update_services.installer.apply',{'side_effect':install_files}),
                ('modules.app_update_services.installer.subprocess.run',{'return_value':SimpleNamespace(returncode=0)}),
                ('modules.app_update_services.installer.subprocess.Popen',{'side_effect':reopen}),
                ('modules.app_update_services.cache.cleanup_stage',{'return_value':True})):
                stack.enter_context(patch(target,**kwargs))
            if broken_archive:stack.enter_context(patch('modules.app_update_services.archive.create_desktop_archive',side_effect=OSError('Desktop unavailable')))
            result=run_install(stage/'job.json')
        return result,restarted

    def test_installer_archives_and_writes_result_before_restart(self):
        result,restarted=self.install()
        self.assertEqual(result['status'],'applied');self.assertTrue(result['safe_to_restart'])
        self.assertEqual(restarted[0][0][1:],['--update-result','a'*64])

    def test_regular_install_has_no_export_or_result_argument(self):
        result,restarted=self.install(automatic=False)
        self.assertEqual(restarted[0][0],[str(self.root/'WinBox.exe')])
        self.assertNotIn('archive_path',result);self.assertEqual(list(self.desktop.iterdir()),[])

    def test_archive_failure_preserves_update_and_restarts_with_error_result(self):
        result,restarted=self.install(broken_archive=True)
        self.assertEqual(result['status'],'applied');self.assertIn('Desktop unavailable',result['archive_error'])
        self.assertNotIn('archive_path',result);self.assertEqual(restarted[0][1]['archive_error'],result['archive_error'])

    def test_update_failure_never_exports(self):
        result,restarted=self.install(failed_update=True)
        self.assertEqual(result['status'],'failed');self.assertNotIn('archive_path',result)
        self.assertEqual(list(self.desktop.iterdir()),[]);self.assertTrue(restarted)

if __name__=='__main__':unittest.main()

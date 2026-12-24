"""离线包校验、路径隔离与安全暂存回归。"""
import hashlib
import json
import os
import tempfile
from threading import Event
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from modules.app_update_services.offline_package import (
    export_offline_package, stage_offline_package, verify_offline_package,
)


class OfflinePackageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        self.root = base / "installed"
        self.root.mkdir()
        self.desktop = base / "desktop"
        self.desktop.mkdir()
        self.files = {
            "WinBox.exe": b"winbox executable fixture",
            "resources/WinBoxUpdateWorker.exe": b"update worker fixture",
            "user_scripts/custom.py": b"print('custom')",
        }
        for name, data in self.files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        (self.root / "config").mkdir()
        (self.root / "config/settings.ini").write_text("[ui]\ntheme=light.qss\n", encoding="utf-8")
        self.catalog = {
            "version": "2.5.4", "resource_revision": 0,
            "files": [{"path": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                      for name, data in self.files.items()],
        }

    def export(self):
        return export_offline_package(self.root, self.catalog, self.desktop)

    @staticmethod
    def rewrite_manifest(archive, payload):
        from modules.app_update_services.manifest import canonical
        payload.pop("manifest_sha256", None)
        payload["manifest_sha256"] = hashlib.sha256(canonical(payload)).hexdigest()
        temporary = archive.with_suffix(".rewrite.zip")
        with zipfile.ZipFile(archive) as source, zipfile.ZipFile(temporary, "w") as target:
            for info in source.infolist():
                if info.filename != "WinBox/offline-package.json":
                    target.writestr(info, source.read(info))
            target.writestr("WinBox/offline-package.json", json.dumps(payload))
        temporary.replace(archive)

    def test_export_embeds_manifest_and_stages_without_touching_configuration(self):
        archive = self.export()
        self.assertEqual(len(list(self.desktop.iterdir())), 1)
        with zipfile.ZipFile(archive) as package:
            self.assertIn("WinBox/offline-package.json", package.namelist())
        checked = verify_offline_package(archive)
        self.assertEqual(checked["version"], "2.5.4")
        self.assertEqual({item["path"] for item in checked["files"]}, set(self.files))
        stage = self.root / ".winbox-update" / hashlib.sha256(archive.read_bytes()).hexdigest()
        progress = []
        staged = stage_offline_package(self.root, stage, archive, progress=lambda *values: progress.append(values))
        self.assertIn("checking_zip", {item[0] for item in progress})
        self.assertIn("staging", {item[0] for item in progress})
        self.assertEqual(len(staged["files"]), len(self.files))
        for name, data in self.files.items():
            item = next(row for row in staged["files"] if row["path"] == name)
            self.assertEqual((stage / (item["sha256"] + ".file")).read_bytes(), data)
        self.assertEqual((self.root / "config/settings.ini").read_text(encoding="utf-8"), "[ui]\ntheme=light.qss\n")

    def test_manifest_tampering_is_rejected_even_when_archive_matches(self):
        archive = self.export()
        with zipfile.ZipFile(archive) as package:
            payload = json.loads(package.read("WinBox/offline-package.json"))
        payload["files"][0]["sha256"] = "0" * 64
        self.rewrite_manifest(archive, payload)
        with self.assertRaisesRegex(ValueError, "文件指纹"):
            verify_offline_package(archive)

    def test_unlisted_and_unsafe_zip_entries_are_rejected(self):
        archive = self.export()
        with zipfile.ZipFile(archive, "a") as package:
            package.writestr("WinBox/unknown.exe", b"not listed")
        with zipfile.ZipFile(archive) as package:
            payload = json.loads(package.read("WinBox/offline-package.json"))
        self.rewrite_manifest(archive, payload)
        with self.assertRaisesRegex(ValueError, "Protected user path"):
            verify_offline_package(archive)

    def test_archive_tampering_is_rejected_at_integrity_layer(self):
        archive = self.export()
        with zipfile.ZipFile(archive) as package:
            payload = json.loads(package.read("WinBox/offline-package.json"))
        payload["files"][0]["sha256"] = "0" * 64
        self.rewrite_manifest(archive, payload)
        with self.assertRaisesRegex(ValueError, "文件指纹"):
            verify_offline_package(archive)

    def test_installer_refuses_package_downgrade(self):
        archive = self.export()
        newer = dict(self.catalog, version="3.0.0")
        (self.root / "resources/app-update-baseline.json").parent.mkdir(parents=True, exist_ok=True)
        (self.root / "resources/app-update-baseline.json").write_text(json.dumps(newer), encoding="utf-8")
        stage = self.root / ".winbox-update" / hashlib.sha256(archive.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError, "降级"):
            stage_offline_package(self.root, stage, archive)

    def test_tampered_zip_or_manifest_is_rejected(self):
        archive = self.export()
        temporary = archive.with_suffix(".tampered.zip")
        with zipfile.ZipFile(archive) as source, zipfile.ZipFile(temporary, "w") as target:
            for info in source.infolist():
                data = source.read(info)
                if info.filename == "WinBox/WinBox.exe":
                    data += b"tamper"
                target.writestr(info, data)
        temporary.replace(archive)
        with self.assertRaisesRegex(ValueError, "大小"):
            verify_offline_package(archive)

    def test_manifest_path_traversal_is_rejected(self):
        archive = self.export()
        with zipfile.ZipFile(archive) as package:
            payload = json.loads(package.read("WinBox/offline-package.json"))
        payload["files"][0]["path"] = "../outside.exe"
        self.rewrite_manifest(archive, payload)
        with self.assertRaises(ValueError):
            verify_offline_package(archive)

    def test_export_failure_removes_new_outputs(self):
        with self.assertRaises(InterruptedError):
            export_offline_package(self.root, self.catalog, self.desktop, cancel=lambda: True)
        self.assertEqual(list(self.desktop.iterdir()), [])

    def test_offline_installer_validates_then_transactionally_replaces_managed_files(self):
        archive = self.export()
        target = self.root / "target"
        target.mkdir()
        (target / "WinBox.exe").write_bytes(b"old application")
        (target / "config").mkdir()
        local_config = target / "config/settings.ini"
        local_config.write_text("[ui]\ntheme=dark.qss\n", encoding="utf-8")
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        stage = target / ".winbox-update" / digest
        stage.mkdir(parents=True)
        job = stage / "job.json"
        job.write_text(json.dumps({
            "parent_pid": 123, "offline_archive": str(archive),
        }), encoding="utf-8")
        with patch.dict(os.environ, {"WINBOX_USER_CONFIG_DIR": str(self.root / "user-config")}), \
             patch("modules.platform_services.app_update_install.wait_for_parent"), \
             patch("modules.app_update_services.installer.subprocess.run", return_value=SimpleNamespace(returncode=0)), \
             patch("modules.app_update_services.installer.subprocess.Popen"):
            from modules.app_update_services.installer import run_install
            result = run_install(job)
        self.assertEqual(result["status"], "applied", result)
        self.assertEqual((target / "WinBox.exe").read_bytes(), self.files["WinBox.exe"])
        self.assertEqual(local_config.read_text(encoding="utf-8"), "[ui]\ntheme=dark.qss\n")
        self.assertFalse((target / ".winbox-update/active.json").exists())
        self.assertTrue(result["cleanup_pending"])
        self.assertTrue(stage.exists())
        from modules.app_update_services.official_config_install import apply_completed_update
        from modules.app_update_services.cache import prune_completed
        self.assertFalse(apply_completed_update(target))
        prune_completed(target)
        self.assertFalse(stage.exists())

    def test_startup_prune_removes_deferred_offline_transaction_completely(self):
        from modules.app_update_services.cache import prune_completed
        stage = self.root / ".winbox-update" / ("c" * 64)
        (stage / "backup").mkdir(parents=True)
        (stage / "backup/0").write_bytes(b"prior bytes")
        (stage / "WinBoxUpdater.exe").write_bytes(b"locked helper is now released")
        (stage / (hashlib.sha256(b"staged").hexdigest() + ".file")).write_bytes(b"staged")
        (stage / "job.json").write_text("{}", encoding="utf-8")
        (stage / "journal.json").write_text(json.dumps({
            "schema": 1, "state": "complete", "source": "offline",
            "version": "2.5.4", "entries": [{"path": "WinBox.exe", "before": "a" * 64}],
        }), encoding="utf-8")
        prune_completed(self.root)
        self.assertFalse(stage.exists())

    def test_startup_cache_cleanup_adapts_event_to_cancel_predicate(self):
        from modules.desktop_shell.startup_cache_cleanup import cleanup_startup_caches
        event = Event()
        with patch("modules.config_manager.BASE_DIR", self.root), \
             patch("modules.update_services.update_workspace.cleanup_stale_update_workspaces"), \
             patch("modules.app_update_services.retirement.cleanup_retired") as retired, \
             patch("modules.app_update_services.cache.prune_completed") as prune, \
             patch("modules.app_update_services.diagnostics.persist_operation"):
            cleanup_startup_caches(event, lambda *_: None, self.root / "update-work")
        self.assertEqual(retired.call_args.args, (self.root,))
        self.assertEqual(prune.call_args.args, (self.root,))
        self.assertFalse(retired.call_args.kwargs["cancel"]())
        self.assertFalse(prune.call_args.kwargs["cancel"]())
        event.set()
        self.assertTrue(retired.call_args.kwargs["cancel"]())
        self.assertTrue(prune.call_args.kwargs["cancel"]())

    def test_startup_maintenance_removes_completed_offline_stage(self):
        """走真实启动维护入口回收成功事务，不影响用户文件。"""
        from modules.desktop_shell.startup_cache_cleanup import cleanup_startup_caches
        stage = self.root / ".winbox-update" / ("d" * 64)
        (stage / "backup").mkdir(parents=True)
        (stage / "backup/0").write_bytes(b"old application")
        (stage / "WinBoxUpdateWorker.exe").write_bytes(b"released worker")
        (stage / ("a" * 64 + ".file")).write_bytes(b"staged application")
        (stage / "journal.json").write_text(json.dumps({
            "schema": 1, "state": "complete", "source": "offline",
            "version": "2.5.4", "entries": [{"path": "WinBox.exe"}],
        }), encoding="utf-8")
        with patch("modules.config_manager.BASE_DIR", self.root):
            cleanup_startup_caches(Event(), lambda *_: None, self.root / "update-work")
        self.assertFalse(stage.exists())
        for name, content in self.files.items():
            self.assertEqual((self.root / name).read_bytes(), content)

    def test_cancelled_startup_maintenance_does_not_prune_transactions(self):
        """启动维护已取消时，不继续进入事务回收。"""
        from modules.desktop_shell.startup_cache_cleanup import cleanup_startup_caches
        event = Event()
        event.set()
        with patch("modules.config_manager.BASE_DIR", self.root), \
             patch("modules.update_services.update_workspace.cleanup_stale_update_workspaces"), \
             patch("modules.app_update_services.retirement.cleanup_retired") as retired, \
             patch("modules.app_update_services.cache.prune_completed") as prune:
            cleanup_startup_caches(event, lambda *_: None, self.root / "update-work")
        retired.assert_not_called()
        prune.assert_not_called()

    def test_offline_export_and_import_write_success_and_failure_diagnostics(self):
        from modules.app_update_services.diagnostics import snapshot
        archive = self.export()
        events = [json.loads(row[0]) for row in snapshot()]
        self.assertIn("offline_export_started", {row.get("event") for row in events})
        completed = next(row for row in events if row.get("event") == "offline_export_completed"
                         and row.get("archive_name") == archive.name)
        self.assertEqual(completed["archive_name"], archive.name)
        self.assertGreater(completed["archive_size"], 0)
        verify_offline_package(archive)
        events = [json.loads(row[0]) for row in snapshot()]
        verified = next(row for row in events if row.get("event") == "offline_import_verified"
                        and row.get("archive_name") == archive.name)
        self.assertEqual(verified["version"], self.catalog["version"])
        self.assertEqual(verified["manifest_source"], "embedded")
        self.assertEqual(verified["archive_name"], archive.name)
        damaged = archive.with_name("damaged.zip")
        damaged.write_bytes(b"not a zip")
        with self.assertRaises(Exception):
            verify_offline_package(damaged)
        events = [json.loads(row[0]) for row in snapshot()]
        self.assertTrue(any(row.get("event") == "offline_import_failed" for row in events))

    def test_failed_import_rolls_back_program_configuration_and_baseline(self):
        """安装校验失败时恢复全部字节，重启检查不受残留事务影响。"""
        from modules.app_update_services.installer import run_install
        from modules.app_update_services.official_config_install import apply_completed_update
        archive = self.export()
        for failure in ("startup", "migration"):
            with self.subTest(failure=failure):
                target = self.root / failure
                (target / "config").mkdir(parents=True)
                (target / "resources").mkdir()
                old_program = b"old runnable application"
                old_config = b"[ui]\r\ntheme=dark.qss\r\n"
                old_baseline = b'{"version":"2.5.3","files":[]}'
                (target / "WinBox.exe").write_bytes(old_program)
                (target / "config/settings.ini").write_bytes(old_config)
                (target / "resources/app-update-baseline.json").write_bytes(old_baseline)
                stage = target / ".winbox-update" / hashlib.sha256(archive.read_bytes()).hexdigest()
                stage.mkdir(parents=True)
                job = stage / "job.json"
                job.write_text(json.dumps({"parent_pid":123,"offline_archive":str(archive)}),encoding="utf-8")
                from contextlib import ExitStack
                with ExitStack() as stack:
                    stack.enter_context(patch.dict(os.environ,{"WINBOX_USER_CONFIG_DIR":str(target / "profile")}))
                    stack.enter_context(patch("modules.platform_services.app_update_install.wait_for_parent"))
                    stack.enter_context(patch("modules.app_update_services.installer.subprocess.Popen"))
                    stack.enter_context(patch("modules.app_update_services.installer.subprocess.run",return_value=SimpleNamespace(returncode=1)))
                    if failure == "migration":
                        stack.enter_context(patch("modules.app_update_services.transaction.migrate_defaults",side_effect=OSError("forced migration failure")))
                    result = run_install(job)
                self.assertEqual(result["status"], "failed", result)
                self.assertTrue(result["safe_to_restart"])
                self.assertEqual((target / "WinBox.exe").read_bytes(), old_program)
                self.assertEqual((target / "config/settings.ini").read_bytes(), old_config)
                self.assertEqual((target / "resources/app-update-baseline.json").read_bytes(), old_baseline)
                self.assertFalse((target / "user_scripts/custom.py").exists())
                self.assertFalse((target / ".winbox-update/active.json").exists())
                self.assertEqual(json.loads((stage / "journal.json").read_text())["state"], "rolled_back")
                from modules.app_update_services.offline_package import cleanup_offline_stage
                backup_files = list((stage / "backup").iterdir())
                self.assertTrue(backup_files)
                self.assertFalse(cleanup_offline_stage(stage))
                self.assertTrue(all(path.exists() for path in backup_files))
                self.assertTrue((stage / "journal.json").exists())
                self.assertFalse(apply_completed_update(target))


if __name__ == "__main__":
    unittest.main()

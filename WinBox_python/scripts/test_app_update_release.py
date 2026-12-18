"""Publisher regression tests with isolated build reports and no cloud credentials."""
import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization

from scripts import publish_app_update as publish
from scripts.app_update_release import write_release_descriptor
from modules.app_update_services.manifest import verify_manifest


class PublisherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "dist").mkdir()
        (self.root / "build/release-logs").mkdir(parents=True)
        self.archive = self.root / "dist/WinBox_v2.0.8_alpha_20261019_1200.zip"
        import zipfile
        with zipfile.ZipFile(self.archive, "w") as archive:
            archive.writestr("WinBox/WinBox.exe", b"verified-build-fixture")
            archive.writestr("WinBox/config/settings.ini", b"[ui]\ntheme=default\n")
        self.descriptor = write_release_descriptor(self.archive, "2.0.8_alpha")
        self.report = self.root / "build/release-logs/build_fixture.json"
        self.report.write_text(json.dumps(dict(status="passed", exit_code=0,
            zip_path=str(self.archive), zip_bytes=self.archive.stat().st_size,
            app_version="2.0.8_alpha", update_descriptor=str(self.descriptor))), encoding="utf-8")
        self.channel = self.root / "channel.json"
        self.channel.write_text(json.dumps(dict(enabled=True,
            manifest_url="https://updates.example.com/manifest")), encoding="utf-8")
        self.notes = self.root / "notes.txt"
        self.notes.write_text("A verified release\nKeep user settings.", encoding="utf-8")
        self.key = Ed25519PrivateKey.generate()
        self.public = base64.b64encode(self.key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
        self.patches = [patch.object(publish, "ROOT", self.root), patch.object(publish, "CHANNEL", self.channel),
                        patch.object(publish, "signing_key", return_value=self.key),
                        patch("modules.app_update_services.trust.PUBLIC_KEY", self.public)]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def test_prepare_uses_verified_archive_and_compiled_public_key(self):
        job = json.loads(publish.prepare(self.descriptor, self.notes).read_text(encoding="utf-8"))
        release = verify_manifest(Path(job["manifest"]).read_bytes(), self.public)
        self.assertIn(job["sha256"], release.url)
        self.assertEqual(release.size, self.archive.stat().st_size)
        self.assertEqual(job["publicKey"], self.public)
        self.assertNotIn("PRIVATE", json.dumps(job))

    def test_alpha_notes_are_optional_and_release_notes_require_user_text(self):
        from scripts.app_update_notes import release_notes, clean_history
        self.assertEqual(release_notes("2.0.12_alpha"), "")
        self.assertEqual(release_notes("2.0.12_alpha", self.notes), self.notes.read_text(encoding="utf-8").strip())
        with self.assertRaises(ValueError):release_notes("2.0.12")
        self.assertEqual(release_notes("2.0.12", self.notes), self.notes.read_text(encoding="utf-8").strip())
        old=[{"version":"2.0.7_alpha","notes":"old prose","published_at":"2026-10-19T12:00:00+08:00"},
             {"version":"2.0.11","notes":"user text","published_at":"date"}]
        cleaned=clean_history(old)
        self.assertEqual(cleaned[0]["notes"], "")
        self.assertEqual(cleaned[1],old[1])
        self.assertEqual(old[0]["notes"],"old prose")
        job=json.loads(publish.prepare(self.descriptor, None, {"history":[old[0]]}).read_text(encoding="utf-8"))
        release=verify_manifest(Path(job["manifest"]).read_bytes(),self.public)
        self.assertEqual(release.notes, "")
        catalog=next(item for item in job["objects"] if item["key"].startswith("catalog/"))
        history=json.loads(Path(catalog["path"]).read_bytes())["history"]
        self.assertTrue(all(item["notes"]=="" for item in history))

    def test_compressed_duplicates_reused_and_corrupt_objects_rejected(self):
        import io
        from scripts.app_update_catalog import compress_stream
        folder=self.root/"objects"
        metadata,artifact=compress_stream(io.BytesIO(b"same bytes"),folder)
        target=Path(artifact["path"]);before=target.stat().st_mtime_ns
        repeated,_=compress_stream(io.BytesIO(b"same bytes"),folder)
        self.assertEqual(metadata,repeated)
        self.assertEqual(target.stat().st_mtime_ns,before)
        self.assertFalse((folder/"writing.part").exists())
        target.write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError,"content hash"):
            compress_stream(io.BytesIO(b"same bytes"),folder)

    def test_public_verification_uses_signed_storage_and_anonymous_download(self):
        import hashlib
        from modules.network_policy import NetworkChannel, CHANNEL_DIRECT
        job=publish.prepare(self.descriptor,self.notes);metadata=json.loads(job.read_text(encoding='utf-8'))
        raw=Path(metadata['manifest']).read_bytes();payload=json.loads(raw)['payload']
        catalog=next(item for item in metadata['objects'] if item['key'].startswith('catalog/'))
        head=MagicMock(status_code=200,headers={'Content-Length':str(metadata['size'])})
        ranged=MagicMock(status_code=206,headers={'Content-Range':'bytes 0-63/'+str(metadata['size'])})
        ranged.iter_content.return_value=[b'PK'+b'x'*62]
        response=MagicMock(status_code=200);response.iter_content.return_value=[Path(catalog['path']).read_bytes()]
        session=MagicMock();session.__enter__.return_value=session
        session.head.return_value.__enter__.return_value=head
        session.get.side_effect=[MagicMock(__enter__=MagicMock(return_value=ranged)),MagicMock(__enter__=MagicMock(return_value=response))]
        with patch.object(publish,'read_previous',return_value=(payload,None,hashlib.sha256(raw).hexdigest())), \
             patch('requests.Session',return_value=session), \
             patch('modules.platform_services.app_update_access.read_code',side_effect=AssertionError('Testing credential must not be read')), \
             patch('modules.network_policy.allowed_channels',return_value=[NetworkChannel(CHANNEL_DIRECT,'fixture')]):
            publish.verify_public(job)
        self.assertFalse(session.trust_env)
        for call in session.get.call_args_list:
            self.assertNotIn('X-WinBox-Test-Code',call.kwargs.get('headers',{}))
            self.assertFalse(call.kwargs['allow_redirects'])

    def test_public_verification_rejects_a_different_signed_storage_release(self):
        from modules.network_policy import NetworkChannel, CHANNEL_DIRECT
        job=publish.prepare(self.descriptor,self.notes)
        with patch.object(publish,'read_previous',return_value=({},None,'0'*64)), \
             patch('requests.Session') as sessions, \
             patch('modules.network_policy.allowed_channels',return_value=[NetworkChannel(CHANNEL_DIRECT,'fixture')]):
            with self.assertRaisesRegex(ValueError,'differs'):
                publish.verify_public(job)
            sessions.assert_not_called()

    def test_changed_archive_or_failed_report_cannot_publish(self):
        self.archive.write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError, "changed"):
            publish.read_descriptor(self.descriptor)

    def test_missing_successful_build_evidence_cannot_publish(self):
        self.report.unlink()
        with self.assertRaisesRegex(ValueError, "successful build"):
            publish.prepare(self.descriptor, self.notes)

    def test_unconfigured_channel_and_empty_notes_cannot_publish(self):
        self.channel.write_text('{"enabled":false,"manifest_url":""}', encoding="utf-8")
        with self.assertRaises(ValueError):
            publish.prepare(self.descriptor, self.notes)

    def test_wrong_signing_key_cannot_change_client_trust(self):
        with patch.object(publish, "signing_key", return_value=Ed25519PrivateKey.generate()):
            with self.assertRaisesRegex(ValueError, "trust root"):
                publish.prepare(self.descriptor, self.notes)

    def test_descriptor_cannot_escape_dist_or_spoof_archive_name(self):
        descriptor = json.loads(self.descriptor.read_text(encoding="utf-8"))
        descriptor["archive"] = "../outside.zip"
        self.descriptor.write_text(json.dumps(descriptor), encoding="utf-8")
        with self.assertRaises(ValueError):
            publish.read_descriptor(self.descriptor)

    def test_explicit_version_is_exact_and_cannot_downgrade(self):
        from scripts import release_app_update
        main=self.root/"main.py";main.write_text('APP_VERSION = "2.0.15_alpha"\n',encoding="utf-8")
        with patch.object(release_app_update,"ROOT",self.root):
            with self.assertRaises(ValueError):release_app_update.allocate_version(requested_version="2.0.1")
            state,path=release_app_update.allocate_version(requested_version="2.1.0")
            self.assertEqual(state["version"],"2.1.0")
            self.assertIn('"2.1.0"',main.read_text(encoding="utf-8"))
            resumed,_=release_app_update.allocate_version(resume=True,requested_version="2.1.0")
            self.assertEqual(resumed["version"],"2.1.0")
            with self.assertRaises(ValueError):release_app_update.allocate_version(resume=True,requested_version="2.1.1")

    def test_preassigned_version_can_be_published_once(self):
        from scripts import release_app_update
        (self.root/'main.py').write_text('APP_VERSION = "2.1.1_alpha"\n',encoding='utf-8')
        state_path=self.root/'build/app-update-logs/active-release.json';state_path.parent.mkdir(parents=True)
        state_path.write_text(json.dumps({'version':'2.1.0','status':'published'}),encoding='utf-8')
        with patch.object(release_app_update,'ROOT',self.root):
            state,path=release_app_update.allocate_version(requested_version='2.1.1_alpha')
            self.assertEqual(state['version'],'2.1.1_alpha');self.assertEqual(state['previous_version'],'2.1.0')
            with self.assertRaises(ValueError):release_app_update.allocate_version(requested_version='2.1.1_alpha')
            state['status']='published';path.write_text(json.dumps(state),encoding='utf-8')
            with self.assertRaises(ValueError):release_app_update.allocate_version(requested_version='2.1.1_alpha')

    def test_allocate_once_and_resume_same_release_version(self):
        from scripts import release_app_update
        main=self.root/"main.py";main.write_text('APP_VERSION = "2.0.8_alpha"\n',encoding="utf-8")
        with patch.object(release_app_update,"ROOT",self.root):
            state,path=release_app_update.allocate_version()
            self.assertEqual(state["version"],"2.0.9_alpha")
            with self.assertRaises(ValueError):release_app_update.allocate_version()
            resumed,_=release_app_update.allocate_version(resume=True)
            self.assertEqual(resumed["version"],"2.0.9_alpha")
            state["status"]="published";path.write_text(json.dumps(state),encoding="utf-8")
            next_state,_=release_app_update.allocate_version()
            self.assertEqual(next_state["version"],"2.0.10_alpha")


if __name__ == "__main__":
    unittest.main()
